"""The backup is pushed only to a GitHub repository shown to be private: ``backup_privacy``, the gate that keeps its
answer, and ``push_backup`` behind both. GitHub is always the fake passed in (no network); git is the real one against
temp repos and a local bare remote, with the calls that name a GitHub address answered by the test.

The address the tool is told to push to is a github.com one, while the real ``origin`` of these temp repos is a local
bare folder (a local folder cannot be a GitHub address), so the test answers ``remote get-url`` with the address and sends
the one allowed ``git push origin main`` to the bare folder."""

import os
import subprocess
from dataclasses import replace

import pytest
from fake_github import NOT_FOUND, FakeGitHub, response
from test_commit import Spy, commit_count, file_note, git, make_bare, make_repo

from transcript_shelf import commit, net
from transcript_shelf.commit import PrivacyGate, PushResult, backup_privacy, flush_outbox, parse_github_remote, push_backup
from transcript_shelf.linestore import LineStore
from transcript_shelf.proc import Result, run
from transcript_shelf.settings import Settings

HTTPS = "https://github.com/someone/transcripts.git"
SSH = "git@github.com:someone/transcripts.git"
REPO_PATH = "/repos/someone/transcripts"
PUBLIC = response(200, {"private": False, "full_name": "someone/transcripts"})
MISSING = response(404, NOT_FOUND)
LS_OK = Result(0, "0123456789abcdef0123456789abcdef01234567\tHEAD\n", "")
LS_FAIL = Result(128, "", "remote: Repository not found.\nfatal: repository not found")


def fake_git(ls_remote=LS_OK):
    """A git that only answers ``ls-remote`` (and records everything it was asked)."""
    calls = []

    def run_(cmd, **kwargs):
        calls.append((list(cmd), kwargs))
        if "ls-remote" in cmd:
            if isinstance(ls_remote, BaseException):
                raise ls_remote
            return ls_remote
        raise AssertionError(f"unexpected git call {cmd}")

    run_.calls = calls
    return run_


# ---- reading the address -----------------------------------------------------------------------------------------

@pytest.mark.parametrize("remote, owner_name", [
    ("https://github.com/someone/transcripts.git", ("someone", "transcripts")),
    ("https://github.com/someone/transcripts", ("someone", "transcripts")),
    ("https://github.com/Some-One1/my.repo_2.git", ("Some-One1", "my.repo_2")),
    ("git@github.com:someone/transcripts.git", ("someone", "transcripts")),
    ("git@github.com:someone/transcripts", ("someone", "transcripts")),
])
def test_ssh_address_read(remote, owner_name):
    assert parse_github_remote(remote) == owner_name


@pytest.mark.parametrize("remote", [
    "", " ", r"C:\Users\MU-user\remote.git", "/tmp/remote.git", "http://github.com/o/n.git", "https://github.com/o",
    "https://github.com/o/n/extra", "https://github.com/o/n.git/", "https://github.com/o/n.git ", " https://github.com/o/n.git",
    "https://github.com.evil.example/o/n.git", "https://evil.example/github.com/o/n.git",
    "https://user:pw@github.com/o/n.git", "https://github.com:443/o/n.git", "https://github.com/o/n.git?x=1",
    "https://github.com/o/n.git#x", "https://github.com//n.git", "https://github.com/o/..", "https://github.com/o/.",
    "https://github.com/-o/n.git", "https://github.com/o_o/n.git", "ssh://git@github.com/o/n.git",
    "git@github.com.evil.example:o/n.git", "git@evil.example:o/n.git", "evil@github.com:o/n.git",
    "git@github.com:o/n/extra.git", "git@github.com:/o/n.git", "--upload-pack=calc", "-oProxyCommand=x",
    "ext::sh -c calc", "https://github.com/o/n.git\n", "https://github.com/o/n\x00.git", "https://github.com/é/n.git",
    "HTTPS://GITHUB.COM/o/n.git", "https://github.com/" + "a" * 40 + "/n.git", "https://github.com/o/" + "n" * 101,
    None, 5,
])
def test_only_the_two_github_shapes_are_read(remote):
    assert parse_github_remote(remote) is None


def test_the_address_reader_is_fast_on_long_input():
    import time

    slowest = 0.0
    for text in ("https://github.com/" + "a-" * 5000, "git@github.com:" + "a" * 100000 + "/x", "https://github.com/o/" + "." * 50000,
                 "a" * 200000, "https://github.com/" + "/" * 50000):
        started = time.perf_counter()
        parse_github_remote(text)
        slowest = max(slowest, time.perf_counter() - started)
    assert slowest < 0.05


# ---- backup_privacy --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("remote", [HTTPS, SSH])
def test_a_public_repository_is_public_without_asking_git_or_sending_a_key(remote):
    github, git_ = FakeGitHub({("GET", REPO_PATH): PUBLIC}), fake_git()
    assert backup_privacy(remote, github, git_) == "public"
    assert github.calls == [("GET", REPO_PATH, None, None)]  # no key, a plain read
    assert git_.calls == []


@pytest.mark.parametrize("remote", ["", r"C:\x\remote.git", "https://example.invalid/t.git", "git@gitlab.com:o/n.git"])
def test_an_address_that_is_not_github_is_never_asked_about(remote):
    github, git_ = FakeGitHub(), fake_git()
    assert backup_privacy(remote, github, git_) == "not_github"
    assert github.calls == [] and git_.calls == []


def test_private_needs_no_push_to_prove():
    """A 404 plus a successful read through the person's own login proves a repository that anyone without a login
    cannot see. Only ``ls-remote`` is run: nothing is pushed to prove it."""
    github, git_ = FakeGitHub({("GET", REPO_PATH): MISSING}), fake_git(LS_OK)
    assert backup_privacy(HTTPS, github, git_) == "private"
    (cmd, kwargs), = git_.calls
    assert cmd == ["git", "ls-remote", "--", HTTPS]
    assert kwargs["timeout"] == 60
    assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0" and kwargs["env"]["GCM_INTERACTIVE"] == "never"
    assert kwargs["env"]["PATH"] == os.environ["PATH"]  # the rest of the environment goes on as it was
    assert github.calls == [("GET", REPO_PATH, None, None)]


def test_404_without_ls_remote_success_is_unknown():
    github = FakeGitHub({("GET", REPO_PATH): MISSING})
    assert backup_privacy(HTTPS, github, fake_git(LS_FAIL)) == "unknown"
    assert backup_privacy(HTTPS, github, fake_git(Result(-1, "", "", timed_out=True))) == "unknown"
    assert backup_privacy(HTTPS, github, fake_git(FileNotFoundError("git"))) == "unknown"
    assert backup_privacy(HTTPS, github, fake_git(OSError(5, "denied"))) == "unknown"


@pytest.mark.parametrize("answer", [
    response(403, {"message": "API rate limit exceeded"}), response(500), response(502), response(200, ["x"]),
    response(200, {"private": True}), response(200, {}), response(200, {"private": "false"}), response(200),
    response(301), response(304), response(401), net.NetError("The connection to the server failed."),
    OSError("boom"),
])
def test_anything_else_is_unknown_and_git_is_not_asked(answer):
    github, git_ = FakeGitHub({("GET", REPO_PATH): answer}), fake_git()
    assert backup_privacy(HTTPS, github, git_) == "unknown"
    assert git_.calls == []  # only a clean 404 leads to the read through the person's login


def test_a_bug_in_the_call_is_not_swallowed_as_an_answer():
    github = FakeGitHub({("GET", REPO_PATH): RuntimeError("a bug")})
    with pytest.raises(RuntimeError):
        backup_privacy(HTTPS, github, fake_git())


# ---- the gate: what is kept and what is asked again ----------------------------------------------------------------

def test_private_and_public_are_kept_until_the_address_changes():
    github, git_ = FakeGitHub({("GET", REPO_PATH): MISSING}), fake_git(LS_OK)
    gate = PrivacyGate(github, git_)
    assert [gate(HTTPS) for _ in range(3)] == ["private"] * 3
    assert len(github.calls) == 1 and len(git_.calls) == 1
    other = FakeGitHub({("GET", "/repos/someone/other"): PUBLIC})
    gate = PrivacyGate(other, fake_git())
    assert [gate("https://github.com/someone/other.git") for _ in range(2)] == ["public"] * 2
    assert len(other.calls) == 1


def test_unknown_is_asked_again_every_time():
    github = FakeGitHub({("GET", REPO_PATH): net.NetError("The connection to the server failed.")})
    gate = PrivacyGate(github, fake_git())
    assert [gate(HTTPS) for _ in range(3)] == ["unknown"] * 3
    assert len(github.calls) == 3
    github.routes[("GET", REPO_PATH)] = PUBLIC  # the network is back
    assert gate(HTTPS) == "public" and gate(HTTPS) == "public" and len(github.calls) == 4


def test_a_changed_address_is_asked_about_afresh():
    github = FakeGitHub({("GET", REPO_PATH): PUBLIC, ("GET", "/repos/someone/second"): MISSING})
    gate = PrivacyGate(github, fake_git(LS_OK))
    assert gate(HTTPS) == "public"
    assert gate("https://github.com/someone/second.git") == "private"
    assert gate(HTTPS) == "public"  # the answer for the first was replaced by the second; it is asked once more
    assert github.paths() == [REPO_PATH, "/repos/someone/second", REPO_PATH]


def test_the_same_repository_in_the_other_spelling_is_still_asked_about_by_address():
    github = FakeGitHub({("GET", REPO_PATH): PUBLIC})
    gate = PrivacyGate(github, fake_git())
    assert (gate(HTTPS), gate(SSH)) == ("public", "public")  # a different address text is a change: asked again
    assert len(github.calls) == 2


# ---- push_backup behind the gate -------------------------------------------------------------------------------------

@pytest.fixture
def repo(tmp_path):
    return make_repo(tmp_path / "transcripts")


@pytest.fixture
def bare(tmp_path, repo):
    path = make_bare(tmp_path / "remote.git")
    git(repo, "remote", "add", "origin", str(path))
    return path


@pytest.fixture
def settings(tmp_path, repo):
    return Settings(transcripts=repo, transcripts_remote=HTTPS, engine=tmp_path / "engine",
                    ytdlp=tmp_path / "yt-dlp.exe", word_list="x.", home=tmp_path / "home")


@pytest.fixture
def store(tmp_path):
    line = LineStore(tmp_path / "line.db")
    yield line
    line.close()


def pushing_git(repo, bare, events=None, ls_remote=LS_OK):
    """Real git, except that the push address reads as the GitHub address and ``ls-remote`` answers as given; the one
    allowed push goes to the local bare folder."""
    def handler(cmd, kwargs):
        if events is not None:
            events.append(cmd[3] if cmd[:2] == ["git", "-C"] else cmd[1])
        if "get-url" in cmd:
            return Result(0, HTTPS + "\n", "")
        if "ls-remote" in cmd:
            return ls_remote
        if cmd[3:4] == ["push"] and cmd[-2] == HTTPS:  # the push names the verified address; it goes to the stand-in
            return run([*cmd[:-2], str(bare), cmd[-1]], **kwargs)
        return None

    return Spy(handler)


def gate_for(github, ls_remote=LS_OK):
    return PrivacyGate(github, fake_git(ls_remote))


def test_public_backup_never_pushed(settings, repo, bare):
    spy = pushing_git(repo, bare)
    result = push_backup(settings, spy, privacy=gate_for(FakeGitHub({("GET", REPO_PATH): PUBLIC})))
    assert (result.state, result.reason, result.ahead) == ("needs_you", "public", 1)
    assert "public" in result.message and spy.commands("push") == []
    assert git(bare, "rev-parse", "--verify", "--quiet", "main", check=False).returncode != 0  # the remote got nothing


def test_private_backup_pushed(settings, repo, bare):
    spy = pushing_git(repo, bare)
    result = push_backup(settings, spy, privacy=gate_for(FakeGitHub({("GET", REPO_PATH): MISSING})))
    assert result.state == "pushed" and result.ahead == 0
    assert git(bare, "rev-parse", "main").stdout == git(repo, "rev-parse", "main").stdout


def test_the_check_is_made_before_any_push(settings, repo, bare):
    events = []
    github = FakeGitHub({("GET", REPO_PATH): lambda *a: events.append("github") or MISSING})
    push_backup(settings, pushing_git(repo, bare, events), privacy=PrivacyGate(github, pushing_git(repo, bare, events)))
    assert events.index("github") < events.index("push")
    assert "ls-remote" in events and events.index("ls-remote") < events.index("push")


def test_non_github_or_unknown_backup_not_pushed_with_reason(settings, repo, bare):
    local = replace(settings, transcripts_remote=str(bare))
    spy = Spy()
    result = push_backup(local, spy, privacy=gate_for(FakeGitHub()))
    assert (result.state, result.reason) == ("needs_you", "not_github") and "GitHub" in result.message
    assert spy.commands("push") == []
    offline = FakeGitHub({("GET", REPO_PATH): net.NetError("The connection to the server failed.")})
    spy = pushing_git(repo, bare)
    result = push_backup(settings, spy, privacy=gate_for(offline))
    assert (result.state, result.reason, result.ahead) == ("pending", "unknown", 1)
    assert "private" in result.message and "again" in result.message
    assert spy.commands("push") == []
    assert git(bare, "rev-parse", "--verify", "--quiet", "main", check=False).returncode != 0


def test_unknown_at_start_rechecked_before_next_push(settings, repo, bare, store):
    """Offline at start only delays the backup: the next push asks again, and goes out once GitHub answers."""
    github = FakeGitHub({("GET", REPO_PATH): net.NetError("The connection to the server failed.")})
    gate = gate_for(github)
    spy = pushing_git(repo, bare)
    assert push_backup(settings, spy, privacy=gate).state == "pending"
    file_note(store, repo)
    assert flush_outbox(store, settings, spy).committed  # a batch is committed meanwhile
    assert push_backup(settings, spy, privacy=gate).state == "pending"  # still offline: asked again, still waiting
    assert len(github.calls) == 2 and spy.commands("push") == []
    github.routes[("GET", REPO_PATH)] = MISSING
    result = push_backup(settings, spy, privacy=gate)
    assert result.state == "pushed" and len(github.calls) == 3
    assert git(bare, "rev-parse", "main").stdout == git(repo, "rev-parse", "main").stdout


def test_nothing_to_push_and_not_known_to_be_private_is_just_nothing(settings, repo, bare):
    git(repo, "push", "-q", str(bare), "main")
    git(repo, "update-ref", commit.pushed_ref(HTTPS), "main")  # what a push to this address records
    offline = FakeGitHub({("GET", REPO_PATH): net.NetError("The connection to the server failed.")})
    assert push_backup(settings, pushing_git(repo, bare), privacy=gate_for(offline)) == PushResult("nothing", 0, "")


def test_a_public_repository_is_found_at_start_even_with_nothing_to_push(settings, repo, bare):
    git(repo, "push", "-q", str(bare), "main")
    git(repo, "update-ref", commit.pushed_ref(HTTPS), "main")
    result = push_backup(settings, pushing_git(repo, bare), privacy=gate_for(FakeGitHub({("GET", REPO_PATH): PUBLIC})))
    assert (result.state, result.reason) == ("needs_you", "public")


def test_replacement_address_checked_before_push(settings, repo, bare, tmp_path):
    """After the address is replaced, nothing goes to the new one until it has been shown private."""
    github = FakeGitHub({("GET", REPO_PATH): MISSING, ("GET", "/repos/someone/replacement"): PUBLIC})
    gate = gate_for(github)
    spy = pushing_git(repo, bare)
    assert push_backup(settings, spy, privacy=gate).state == "pushed"
    replacement = "https://github.com/someone/replacement.git"
    (repo / "later.md").write_text("later\n", encoding="utf-8")
    git(repo, "add", "--", "later.md")
    git(repo, "commit", "-q", "-m", "later")

    def handler(cmd, kwargs):
        if "get-url" in cmd:
            return Result(0, replacement + "\n", "")
        return None

    again = Spy(handler)
    result = push_backup(replace(settings, transcripts_remote=replacement), again, privacy=gate)
    assert (result.state, result.reason) == ("needs_you", "public")
    assert again.commands("push") == []
    assert github.paths() == [REPO_PATH, "/repos/someone/replacement"]


def test_repo_turned_public_stops_pushes(settings, repo, bare):
    """A repository made public is found at the next start (a new gate): from then on nothing is pushed and the
    window gets a needs-you answer."""
    first = gate_for(FakeGitHub({("GET", REPO_PATH): MISSING}))
    spy = pushing_git(repo, bare)
    assert push_backup(settings, spy, privacy=first).state == "pushed"
    (repo / "more.md").write_text("more\n", encoding="utf-8")
    git(repo, "add", "--", "more.md")
    git(repo, "commit", "-q", "-m", "more")
    before = git(bare, "rev-parse", "main").stdout
    after_restart = gate_for(FakeGitHub({("GET", REPO_PATH): PUBLIC}))
    result = push_backup(settings, spy, privacy=after_restart)
    assert (result.state, result.reason, result.ahead) == ("needs_you", "public", 1)
    assert git(bare, "rev-parse", "main").stdout == before and commit_count(repo) == 2  # the new commit stays here


def test_the_default_checks_through_net_github_and_the_real_function(settings, repo, bare, monkeypatch):
    """With no gate given the call still checks (it cannot push unchecked): ``backup_privacy`` is what answers."""
    asked = []
    monkeypatch.setattr(commit, "backup_privacy",
                        lambda remote, github=None, git=None, cwd=None: asked.append((remote, cwd)) or "public")
    result = push_backup(settings, pushing_git(repo, bare))
    assert asked == [(HTTPS, repo)] and result.reason == "public"  # asked about the address, in the transcripts repo


def test_no_remote_setting_makes_no_check_at_all(settings, repo, bare):
    github = FakeGitHub()
    spy = Spy()
    assert push_backup(replace(settings, transcripts_remote=""), spy, privacy=gate_for(github)) == PushResult("off", 0, "")
    assert github.calls == [] and spy.calls == []


def commit_file(repo, name):
    (repo / name).write_text(name, encoding="utf-8")
    git(repo, "add", "--", name)
    git(repo, "commit", "-q", "-m", name)


def test_the_private_answer_allows_one_push_and_the_next_push_asks_github_again(settings, repo, bare):
    """Was ``..._is_not_re_asked_for_each_push_in_one_run``: the answer used to stand for the whole session, so one check
    served every push (a backup made public meanwhile kept receiving them). Now a push uses the answer up: one check per push."""
    github = FakeGitHub({("GET", REPO_PATH): MISSING})
    gate = gate_for(github)
    spy = pushing_git(repo, bare)
    for number, name in enumerate(("a.md", "b.md", "c.md"), start=1):
        commit_file(repo, name)
        assert push_backup(settings, spy, privacy=gate).state == "pushed"
        assert len(github.calls) == number  # one GitHub call for each push, no more
    assert len(spy.commands("push")) == 3


def test_a_repository_made_public_between_two_pushes_gets_no_second_push(settings, repo, bare):
    github = FakeGitHub({("GET", REPO_PATH): MISSING})
    gate = gate_for(github)
    spy = pushing_git(repo, bare)
    commit_file(repo, "a.md")
    assert push_backup(settings, spy, privacy=gate).state == "pushed"
    github.routes[("GET", REPO_PATH)] = PUBLIC  # made public while the app keeps running; same gate, same address
    commit_file(repo, "b.md")
    before = git(bare, "rev-parse", "main").stdout
    result = push_backup(settings, spy, privacy=gate)
    assert (result.state, result.reason, result.ahead) == ("needs_you", "public", 1)
    assert len(github.calls) == 2  # the check was asked again
    assert len(spy.commands("push")) == 1 and git(bare, "rev-parse", "main").stdout == before  # the second note stayed here


class Clock:
    """A clock the test moves (the gate's ``clock``, in seconds)."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_asking_and_not_pushing_does_not_use_the_private_answer_up(settings, repo, bare):
    """Only a push that was attempted spends the answer: idle asks (nothing to send) keep it for a push that follows within
    two minutes (the next test is what happens after that), so they cost no checks."""
    github = FakeGitHub({("GET", REPO_PATH): MISSING})
    gate = gate_for(github)
    spy = pushing_git(repo, bare)
    assert push_backup(settings, spy, privacy=gate).state == "pushed"  # check 1, spent by the push
    assert [push_backup(settings, spy, privacy=gate).state for _ in range(3)] == ["nothing"] * 3  # check 2, then kept
    assert len(github.calls) == 2
    commit_file(repo, "a.md")
    assert push_backup(settings, spy, privacy=gate).state == "pushed"  # uses check 2, no new one
    assert len(github.calls) == 2
    commit_file(repo, "b.md")
    assert push_backup(settings, spy, privacy=gate).state == "pushed"  # check 3
    assert len(github.calls) == 3


def test_a_private_answer_kept_by_an_idle_ask_is_not_used_for_a_push_after_two_minutes(settings, repo, bare):
    """The review's scenario: the app starts in sync, an idle ask stores "private", the repository is made public later, and a
    note is filed. The stored answer is too old by then, so the push asks again and is refused."""
    github = FakeGitHub({("GET", REPO_PATH): MISSING})
    clock = Clock()
    gate = PrivacyGate(github, fake_git(LS_OK), clock=clock)
    spy = pushing_git(repo, bare)
    assert push_backup(settings, spy, privacy=gate).state == "pushed"
    assert push_backup(settings, spy, privacy=gate).state == "nothing"  # the idle ask: "private" is kept
    github.routes[("GET", REPO_PATH)] = PUBLIC  # made public meanwhile
    clock.now += 121
    commit_file(repo, "a.md")
    before = git(bare, "rev-parse", "main").stdout
    result = push_backup(settings, spy, privacy=gate)
    assert (result.state, result.reason) == ("needs_you", "public")
    assert len(spy.commands("push")) == 1 and git(bare, "rev-parse", "main").stdout == before  # no push command, nothing sent
    assert len(github.calls) == 3  # asked again


def test_a_private_answer_is_good_for_exactly_two_minutes(settings, repo, bare):
    github = FakeGitHub({("GET", REPO_PATH): MISSING})
    clock = Clock()
    gate = PrivacyGate(github, fake_git(LS_OK), clock=clock)
    spy = pushing_git(repo, bare)
    assert push_backup(settings, spy, privacy=gate).state == "pushed"
    assert push_backup(settings, spy, privacy=gate).state == "nothing"  # asked at time 0
    clock.now += 120  # at the limit: still used
    commit_file(repo, "a.md")
    assert push_backup(settings, spy, privacy=gate).state == "pushed"
    assert len(github.calls) == 2


def test_only_a_private_answer_grows_old():
    github = FakeGitHub({("GET", REPO_PATH): PUBLIC})
    clock = Clock()
    gate = PrivacyGate(github, fake_git(), clock=clock)
    assert gate(HTTPS) == "public"
    clock.now += 100_000
    assert gate(HTTPS) == "public" and len(github.calls) == 1  # a public answer stands until the address changes


def test_a_private_answer_from_a_check_that_finished_long_before_it_was_read_is_not_used(settings, repo, bare):
    """With ``submit`` the answer is as old as the check, not as old as the read: a worker busy with a long filing reads it
    late, and a new check is started instead."""
    from transcript_shelf.background import Background

    bg = Background()
    try:
        github = FakeGitHub({("GET", REPO_PATH): MISSING})
        clock = Clock()
        gate = PrivacyGate(github, fake_git(LS_OK), bg.submit, clock=clock)
        spy = pushing_git(repo, bare)
        assert push_backup(settings, spy, privacy=gate).reason == "checking"
        wait_until(gate.ready)  # the check ran at time 0
        clock.now += 300  # the worker was busy; the answer is read late
        result = push_backup(settings, spy, privacy=gate)
        assert (result.state, result.reason) == ("pending", "checking") and spy.commands("push") == []
        wait_until(lambda: len(github.calls) == 2 and gate.ready())  # a new check ran, now
        assert push_backup(settings, spy, privacy=gate).state == "pushed"
    finally:
        bg.stop()


def test_a_push_that_was_abandoned_before_it_started_does_not_use_the_answer_up(settings, repo, bare):
    github = FakeGitHub({("GET", REPO_PATH): MISSING})
    gate = gate_for(github)
    spy = pushing_git(repo, bare)
    result = push_backup(settings, spy, privacy=gate, still_wanted=lambda: False)  # the address was changed meanwhile
    assert result.state == "pending" and spy.commands("push") == []
    assert push_backup(settings, spy, privacy=gate).state == "pushed"
    assert len(github.calls) == 1  # the answer from before was still good: nothing was sent with it


def test_a_push_that_failed_still_uses_the_answer_up(settings, repo, bare):
    """The answer allowed one attempt; a failed attempt is an attempt."""
    github = FakeGitHub({("GET", REPO_PATH): MISSING})
    gate = gate_for(github)
    inner = pushing_git(repo, bare)
    refusing = Spy(lambda cmd, kwargs: Result(1, "", "remote: refused") if cmd[3:4] == ["push"] else inner.handler(cmd, kwargs))
    assert push_backup(settings, refusing, privacy=gate).reason == "refused"
    assert push_backup(settings, inner, privacy=gate).state == "pushed"
    assert len(github.calls) == 2


def test_spend_drops_only_a_private_answer_for_that_address():
    github = FakeGitHub({("GET", REPO_PATH): MISSING, ("GET", "/repos/someone/other"): PUBLIC})
    gate = PrivacyGate(github, fake_git(LS_OK))
    assert gate(HTTPS) == "private"
    gate.spend("https://github.com/someone/other.git")  # another address: nothing to drop
    assert gate(HTTPS) == "private" and len(github.calls) == 1
    gate.spend(HTTPS)
    assert gate(HTTPS) == "private" and len(github.calls) == 2  # asked again
    public = PrivacyGate(github, fake_git())
    assert public("https://github.com/someone/other.git") == "public"
    public.spend("https://github.com/someone/other.git")
    assert public("https://github.com/someone/other.git") == "public" and len(github.calls) == 3  # public and not_github stand


def test_the_second_push_on_the_background_thread_waits_for_a_new_check(settings, repo, bare):
    """With ``submit``: after a push has used the answer, the next push is "not yet" while a new check runs, and goes out
    only when that check says private; when it says public nothing is sent."""
    from transcript_shelf.background import Background

    bg = Background()
    try:
        github = FakeGitHub({("GET", REPO_PATH): MISSING})
        gate = PrivacyGate(github, fake_git(LS_OK), bg.submit)
        spy = pushing_git(repo, bare)
        assert push_backup(settings, spy, privacy=gate).reason == "checking"  # the first check starts
        wait_until(gate.ready)
        assert push_backup(settings, spy, privacy=gate).state == "pushed"
        commit_file(repo, "a.md")
        assert gate.ready() is False
        waiting = push_backup(settings, spy, privacy=gate)  # asks again: a new check starts, nothing is sent
        assert (waiting.state, waiting.reason) == ("pending", "checking") and len(spy.commands("push")) == 1
        wait_until(gate.ready)
        github.routes[("GET", REPO_PATH)] = PUBLIC  # made public after that check ran: its answer, "private", is used once
        assert push_backup(settings, spy, privacy=gate).state == "pushed"
        assert len(github.calls) == 2 and len(spy.commands("push")) == 2  # one check for each push
        commit_file(repo, "b.md")
        assert push_backup(settings, spy, privacy=gate).reason == "checking"  # starts the third check; it sees public
        wait_until(gate.ready)
        result = push_backup(settings, spy, privacy=gate)
        assert (result.state, result.reason) == ("needs_you", "public") and len(spy.commands("push")) == 2
        assert len(github.calls) == 3
    finally:
        bg.stop()


def test_a_check_that_raises_stops_the_push_and_is_not_an_answer(settings, repo, bare):
    def broken(remote):
        raise RuntimeError("a bug")

    spy = pushing_git(repo, bare)
    with pytest.raises(RuntimeError):
        push_backup(settings, spy, privacy=broken)
    assert spy.commands("push") == []  # the worker catches it and reports; nothing was pushed


@pytest.mark.parametrize("answer", ["maybe", "", None, "Private", "PRIVATE"])
def test_only_the_exact_word_private_lets_a_push_go(settings, repo, bare, answer):
    spy = pushing_git(repo, bare)
    result = push_backup(settings, spy, privacy=lambda remote: answer)
    assert result.state != "pushed" and spy.commands("push") == []


def wait_until(condition, seconds=5.0):
    import time

    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.005)
    assert condition()


def test_the_check_runs_on_the_background_thread_and_the_asker_never_waits_for_it():
    """Given the background thread's ``submit``, the GitHub call and the git read happen there. Asking starts the check and
    answers None at once (the worker goes on taking links); asking again answers once the check is in."""
    import threading

    from transcript_shelf.background import Background

    bg = Background()
    try:
        github = FakeGitHub({("GET", REPO_PATH): MISSING})
        github.block = threading.Event()
        threads = []

        def ls_remote(cmd, **kwargs):
            threads.append(threading.get_ident())
            return LS_OK

        gate = PrivacyGate(github, ls_remote, bg.submit)
        assert gate.ready() is False
        assert gate(HTTPS) is None  # started, and not waited for
        assert github.entered.wait(5) and gate(HTTPS) is None and gate.ready() is False  # still out: still not yet
        assert len(github.calls) == 1  # asking again did not start a second check
        github.block.set()
        wait_until(gate.ready)
        assert gate(HTTPS) == "private" and gate.ready() is False
        assert github.thread_ids and threading.get_ident() not in github.thread_ids + threads
        assert threads and gate(HTTPS) == "private" and len(github.calls) == 1  # kept, as without a thread
    finally:
        bg.stop()


def test_an_unknown_answer_from_the_background_check_is_given_once_and_then_asked_afresh():
    from transcript_shelf.background import Background

    bg = Background()
    try:
        github = FakeGitHub({("GET", REPO_PATH): net.NetError("The connection to the server failed.")})
        gate = PrivacyGate(github, fake_git(), bg.submit)
        assert gate(HTTPS) is None
        wait_until(gate.ready)
        assert gate(HTTPS) == "unknown"
        assert gate(HTTPS) is None  # not kept: the next ask is a new check
        wait_until(gate.ready)
        github.routes[("GET", REPO_PATH)] = PUBLIC
        assert gate(HTTPS) == "unknown" and gate(HTTPS) is None
        wait_until(gate.ready)
        assert gate(HTTPS) == "public" and len(github.calls) == 3
    finally:
        bg.stop()


def test_a_changed_address_while_a_check_is_out_starts_a_check_for_the_new_one():
    import threading

    from transcript_shelf.background import Background

    bg = Background()
    try:
        github = FakeGitHub({("GET", REPO_PATH): MISSING, ("GET", "/repos/someone/second"): PUBLIC})
        github.block = threading.Event()
        gate = PrivacyGate(github, fake_git(), bg.submit)
        assert gate(HTTPS) is None
        assert github.entered.wait(5)
        assert gate("https://github.com/someone/second.git") is None  # the old check's answer is no longer wanted
        github.block.set()
        wait_until(lambda: len(github.calls) == 2 and gate.ready())
        answers = [gate("https://github.com/someone/second.git")]
        assert answers == ["public"]  # the answer given is the new address's own, never the old one's
    finally:
        bg.stop()


def test_a_bug_in_a_check_on_the_background_thread_reaches_the_asker():
    from transcript_shelf.background import Background

    bg = Background()
    try:
        gate = PrivacyGate(FakeGitHub({("GET", REPO_PATH): RuntimeError("a bug")}), fake_git(), bg.submit)
        assert gate(HTTPS) is None
        wait_until(gate.ready)
        with pytest.raises(RuntimeError):
            gate(HTTPS)
        assert gate.ready() is False  # taken: the next ask starts again
    finally:
        bg.stop()


def test_a_check_still_out_is_checking_not_unknown_and_sends_nothing(settings, repo, bare):
    spy = pushing_git(repo, bare)
    result = push_backup(settings, spy, privacy=lambda remote: None)
    assert (result.state, result.reason, result.ahead) == ("pending", "checking", 1)
    assert "checking" in result.message and spy.commands("push") == []
    git(repo, "push", "-q", str(bare), "main")
    git(repo, "update-ref", commit.pushed_ref(HTTPS), "main")
    assert push_backup(settings, spy, privacy=lambda remote: None) == PushResult("nothing", 0, "")


def test_the_probe_runs_in_the_transcripts_repo_with_its_git_configuration(repo):
    """``ls-remote`` is run with the transcripts repo as its working folder, so url rewrites and credential settings of
    that repo apply to the probe as they will to the push."""
    git_ = fake_git(LS_OK)
    assert backup_privacy(HTTPS, FakeGitHub({("GET", REPO_PATH): MISSING}), git_, repo) == "private"
    (_, kwargs), = git_.calls
    assert kwargs["cwd"] == repo
    gate_git = fake_git(LS_OK)
    gate = PrivacyGate(FakeGitHub({("GET", REPO_PATH): MISSING}), gate_git, cwd=repo)
    assert gate(HTTPS) == "private" and gate_git.calls[0][1]["cwd"] == repo


def test_the_real_probe_sees_the_repos_own_url_rewrite(settings, repo, tmp_path):
    """Real git: a ``url.<base>.insteadOf`` rule in the transcripts repo makes the probe read a local bare folder, so the
    probe goes through the repo's own configuration, as the push will. (Run anywhere else it would go to the real
    github.com, which a test never does.)"""
    bare = make_bare(tmp_path / "stand-in.git")
    git(repo, "push", "-q", str(bare), "main")
    git(repo, "config", f"url.{bare.as_posix()}.insteadOf", HTTPS)
    github = FakeGitHub({("GET", REPO_PATH): MISSING})
    assert backup_privacy(HTTPS, github, run, repo) == "private"  # resolved through the repo's rule


def test_origin_changed_while_the_check_is_pending_nothing_reaches_the_new_address(settings, repo, bare, tmp_path):
    """The check can take long. If ``origin`` is pointed somewhere else meanwhile, the address is found different when it
    is read again right before the push, and nothing is sent: not to the new address, not to the old."""
    stranger = make_bare(tmp_path / "stranger.git")
    spy = pushing_git(repo, bare)

    def check(remote):
        git(repo, "remote", "set-url", "origin", str(stranger))  # while the check is out
        git(repo, "remote", "set-url", "--push", "origin", str(stranger))
        return "private"

    real_handler = spy.handler
    reads = {"n": 0}

    def handler(cmd, kwargs):
        if "get-url" in cmd:
            reads["n"] += 1
            return Result(0, (HTTPS if reads["n"] == 1 else str(stranger)) + "\n", "")
        return real_handler(cmd, kwargs)

    spy.handler = handler
    result = push_backup(settings, spy, privacy=check)
    assert (result.state, result.reason) == ("needs_you", "address") and reads["n"] == 2
    assert spy.commands("push") == []
    for target in (bare, stranger):
        assert git(target, "rev-parse", "--verify", "--quiet", "main", check=False).returncode != 0


def test_the_push_goes_to_the_verified_address_itself_never_to_origin_by_name(settings, repo, bare, tmp_path):
    """Even if ``origin`` were repointed after the last read, the push names the verified address, so what the check
    approved is what receives the notes."""
    stranger = make_bare(tmp_path / "stranger.git")
    git(repo, "remote", "set-url", "origin", str(stranger))
    git(repo, "remote", "set-url", "--push", "origin", str(stranger))
    spy = pushing_git(repo, bare)  # reads of the address answer with the verified one, as if nothing had changed yet
    result = push_backup(settings, spy, privacy=lambda remote: "private")
    assert result.state == "pushed"
    (push,) = spy.commands("push")
    sha = git(repo, "rev-parse", "refs/heads/main").stdout.strip()
    assert push[-4:] == ["push", "--", HTTPS, f"{sha}:refs/heads/main"] and "origin" not in push
    assert git(bare, "rev-parse", "main").stdout == git(repo, "rev-parse", "main").stdout
    assert git(stranger, "rev-parse", "--verify", "--quiet", "main", check=False).returncode != 0
    # what a push by name records is recorded too, so the next call knows GitHub has it
    assert push_backup(settings, spy, privacy=lambda remote: "private") == PushResult("nothing", 0, "")


def test_the_workers_backup_uses_a_gate_on_the_background_thread_with_the_repo(monkeypatch):
    """``worker._Backup`` builds its gate from the context's own github, git and submit, and the transcripts repo."""
    from pathlib import Path

    from transcript_shelf import worker

    seen = {}

    class Recorder(PrivacyGate):
        def __init__(self, github, git, submit=None, cwd=None):
            seen.update(github=github, git=git, submit=submit, cwd=cwd)
            super().__init__(github, git, submit, cwd)

    monkeypatch.setattr(worker, "PrivacyGate", Recorder)
    fake_github_, fake_submit, fake_run = FakeGitHub(), (lambda job: None), (lambda *a, **k: None)
    folder = Path("transcripts-folder")
    ctx = worker.Context(Settings(transcripts=folder, transcripts_remote="", engine=None, ytdlp=None, word_list="x.",
                                  home=None), None, None, None, None, git=fake_run, github=fake_github_,
                         submit=fake_submit)
    worker._Backup(ctx)
    assert seen == {"github": fake_github_, "git": fake_run, "submit": fake_submit, "cwd": folder}
    assert worker.Context.__dataclass_fields__["submit"].default is worker.background.submit


def test_ls_remote_failure_text_is_never_shown(settings, repo, bare):
    secret = "remote: SECRET-TOKEN-TEXT in the answer"
    github = FakeGitHub({("GET", REPO_PATH): MISSING})
    result = push_backup(settings, pushing_git(repo, bare), privacy=gate_for(github, Result(128, "", secret)))
    assert "SECRET-TOKEN-TEXT" not in result.message and result.state == "pending"


# ---- Task 22 fix round, finding 9: a verdict is only as old as the address it was asked about ---------------------------

def test_starting_a_check_for_another_address_drops_the_first_ones_cached_answer():
    import threading

    from transcript_shelf.background import Background

    bg = Background()
    try:
        github = FakeGitHub({("GET", REPO_PATH): MISSING, ("GET", "/repos/someone/second"): MISSING})
        gate = PrivacyGate(github, fake_git(LS_OK), bg.submit)
        assert gate(HTTPS) is None
        wait_until(gate.ready)
        assert gate(HTTPS) == "private"  # cached for the first address
        github.block = threading.Event()
        assert gate("https://github.com/someone/second.git") is None  # a check for another address starts, and is out
        github.routes[("GET", REPO_PATH)] = PUBLIC  # meanwhile the first repository was made public
        github.block.set()
        wait_until(lambda: len(github.calls) >= 2)
        assert gate(HTTPS) != "private"  # back to the first address: the old verdict is not offered again
    finally:
        github.block = None
        bg.stop()


def test_forget_drops_the_cached_answer_and_the_pending_check():
    from transcript_shelf.background import Background

    bg = Background()
    try:
        github = FakeGitHub({("GET", REPO_PATH): MISSING})
        gate = PrivacyGate(github, fake_git(LS_OK), bg.submit)
        assert gate(HTTPS) is None
        wait_until(gate.ready)
        assert gate(HTTPS) == "private"
        gate.forget()
        github.routes[("GET", REPO_PATH)] = PUBLIC
        assert gate(HTTPS) is None  # asked afresh, not answered from memory
        wait_until(gate.ready)
        assert gate(HTTPS) == "public"
        gate.forget()
        assert gate.ready() is False and gate.finished() is None  # a finished check nobody read is dropped too
    finally:
        bg.stop()
