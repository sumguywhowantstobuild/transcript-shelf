"""Release plan Task 2: what ``scripts/release_guard.py ship`` decides when CI's run on main has finished. The workflow
(.github/workflows/ship.yml) wakes on every finished CI run, pull requests and forks included, and holds only the right to start
workflows; the guard is the rule. Nothing here calls GitHub: a fake transport answers in the shapes the API has (the same one the
guard's own tests use), git is a throwaway repository, and every refusal and every quiet answer is shown on each way it can be
reached, with the count of what was covered (a count of zero would pass for any rule)."""

import os
import subprocess
from contextlib import contextmanager
from pathlib import Path

import pytest

import test_release_guard as trg
from test_release_guard import git_env  # noqa: F401  (the fixture: git with a configuration of its own)

REPO = trg.REPO
MAIN = trg.MAIN
TOKEN = trg.TOKEN_VALUE
SHIP_WORKFLOW_REF = f"{REPO}/.github/workflows/ship.yml@{MAIN}"
CI_PATH = ".github/workflows/ci.yml"


class Mainline:
    """main: ``first`` (0.2.0), ``tidy`` (0.2.0, another file changed), ``bump`` (0.3.0), ``later`` (0.3.0, another file changed);
    ``side`` forked after ``first`` and is on no way to main; origin/main at ``later`` (what the workflow's full checkout gives)."""

    def __init__(self, tmp_path: Path, env: dict):
        self.env = env
        self.path = tmp_path / "work"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.path)], env=env, check=True, capture_output=True)
        self.first = trg.commit_version(self.path, env, "0.2.0", "first")
        git = self._git
        git("checkout", "-q", "-b", "side")
        self.side = self._touch("side.txt", "side work")
        git("checkout", "-q", "main")
        self.tidy = self._touch("tidy.txt", "no version change")
        self.bump = trg.commit_version(self.path, env, "0.3.0", "bump the version")
        self.later = self._touch("later.txt", "no version change either")
        git("update-ref", "refs/remotes/origin/main", self.later)
        self.git = trg.rg().Git(self.path)

    def _git(self, *args: str) -> str:
        return trg.git(self.path, self.env, *args)

    def _touch(self, name: str, message: str) -> str:
        (self.path / name).write_text(message + "\n", encoding="utf-8", newline="\n")
        self._git("add", "--", name)
        self._git("commit", "-q", "-m", message)
        return self._git("rev-parse", "HEAD")


@pytest.fixture
def line(tmp_path, git_env):
    return Mainline(tmp_path, git_env)


def waking(sha: str, **change) -> dict:
    """The environment ship.yml gives the guard: the finished CI run's facts, as text, and the switch."""
    env = {"GITHUB_EVENT_NAME": "workflow_run", "GITHUB_REPOSITORY": REPO, "GITHUB_REF": MAIN, "GITHUB_WORKFLOW_REF": SHIP_WORKFLOW_REF,
           "GITHUB_TOKEN": TOKEN, "RELEASE_ON_MERGE": "on", "RUN_EVENT": "push", "RUN_CONCLUSION": "success", "RUN_STATUS": "completed",
           "RUN_BRANCH": "main", "RUN_SHA": sha, "RUN_HEAD_REPOSITORY": REPO, "RUN_REPOSITORY": REPO, "RUN_WORKFLOW_PATH": CI_PATH}
    env.update(change)
    return {name: value for name, value in env.items() if value is not None}


def world() -> trg.FakeGitHub:
    fake = trg.FakeGitHub()
    fake.drafts_visible = False  # the token ship holds may not write, so GitHub lists no draft to it
    return fake


def decide(line: Mainline, fake: trg.FakeGitHub, sha: str | None = None, **change) -> dict:
    return trg.rg().ship_decision(waking(line.bump if sha is None else sha, **change), line.git, trg.api_for(fake))


def release_run(title: str, status: str = "in_progress", conclusion: str | None = None, id: int = 800) -> dict:
    return {"id": id, "status": status, "conclusion": conclusion, "display_title": title, "name": title,
            "path": ".github/workflows/release.yml", "event": "workflow_dispatch", "head_branch": "main"}


@contextmanager
def in_repo(line: Mainline):
    here = os.getcwd()
    os.chdir(line.path)
    try:
        yield
    finally:
        os.chdir(here)


def test_a_new_version_on_main_ships_its_commit(line):
    fake = world()
    fake.add_release("v0.2.0", prerelease=True)
    result = decide(line, fake)
    assert result["ship"] is True and result["tag"] == "v0.3.0" and result["source"] == line.bump
    assert set(result) == {"ship", "tag", "source", "reason"} and "0.3.0" in result["reason"]
    assert fake.mutating_calls() == [] and fake.calls  # it asked, and made nothing
    # The tag is looked up by name, the releases and the unfinished runs of the release workflow are read.
    assert any("git/ref/tags/v0.3.0" in url for _, url in fake.calls) and any(url.endswith("/releases?per_page=100&page=1") for _, url in fake.calls)
    assert any("actions/workflows/release.yml/runs" in url for _, url in fake.calls)
    # The commit CI ran on need not be main's head: a later merge may have landed while CI ran.
    assert line.bump != line.later and decide(line, fake, line.bump)["source"] == line.bump
    # The path GitHub gives for a run may carry the ref after the file.
    assert decide(line, fake, RUN_WORKFLOW_PATH=CI_PATH + "@refs/heads/main")["ship"] is True
    # With no release before it at all (the first one) it ships too.
    assert decide(line, world())["ship"] is True


def test_a_merge_without_a_new_version_ships_nothing(line):
    fake = world()
    for sha, label in ((line.tidy, "a change that leaves the version"), (line.later, "a later change that leaves it")):
        result = decide(line, fake, sha)
        assert result["ship"] is False and result["tag"] == "" and result["source"] == "" and "version" in result["reason"], label
    # The version is judged against the commit's first parent: the same version after a merge of a side branch is no change.
    assert decide(line, fake, line.bump)["ship"] is True  # the control: the commit that raised it does ship
    # A commit with no parent has nothing to compare with and is refused, never read as "changed".
    trg.refused_with(lambda: decide(line, fake, line.first), "git show failed")
    assert fake.mutating_calls() == []


def test_a_merge_after_a_failed_release_ships_nothing_unless_it_changes_the_version(line, git_env):
    """0.3.0 was merged and its release failed before the tag was made: no tag, no release. The next ordinary merge is not a
    reason to try again (a failed release is finished by 'Re-run failed jobs', a start by hand, or the next version number)."""
    fake = world()
    assert decide(line, fake, line.bump)["ship"] is True  # the merge that raised the version: it would have shipped
    assert "v0.3.0" not in fake.tag_refs and not fake.releases  # ... and the release failed before anything was made
    quiet = decide(line, fake, line.later)
    assert quiet["ship"] is False and "version" in quiet["reason"]
    # The merge after that raises the version again: that one ships, and only it.
    newer = trg.commit_version(line.path, git_env, "0.3.1", "the next fix")
    git_after = trg.rg().Git(line.path)
    trg.git(line.path, git_env, "update-ref", "refs/remotes/origin/main", newer)
    result = trg.rg().ship_decision(waking(newer), git_after, trg.api_for(fake))
    assert result["ship"] is True and result["tag"] == "v0.3.1" and result["source"] == newer
    # A change of the version to one never published or tagged is a new version whichever way it moved (0.3.1 back to 0.3.0 here);
    # what stops a way back is the rule that it must be higher than every published one (its own test below).
    back = trg.commit_version(line.path, git_env, "0.3.0", "back")
    trg.git(line.path, git_env, "update-ref", "refs/remotes/origin/main", back)
    assert trg.rg().ship_decision(waking(back), trg.rg().Git(line.path), trg.api_for(fake))["tag"] == "v0.3.0"


QUIET = (
    [("RUN_EVENT", v) for v in ("pull_request", "pull_request_target", "workflow_dispatch", "schedule", "release", "", "Push", "push ")]
    + [("RUN_CONCLUSION", v) for v in ("failure", "cancelled", "skipped", "timed_out", "neutral", "action_required", "stale", "", "Success",
                                       "success ")]
    + [("RUN_STATUS", v) for v in ("in_progress", "queued", "waiting", "requested", "")]
    + [("RUN_BRANCH", v) for v in ("side", "mainline", "Main", "refs/heads/main", "main2", "", "main ", "feature/main")]
    + [("RELEASE_ON_MERGE", v) for v in ("", "off", "ON", "On", "on ", " on", "true", "1", "yes", "no")]
    + [("RUN_WORKFLOW_PATH", v) for v in ("", ".github/workflows/site.yml", ".github/workflows/release.yml", ".github/workflows/ci.yml.x",
                                          ".github/workflows/ci.yml@", ".github/workflows/CI.yml", "x/.github/workflows/ci.yml",
                                          ".github/workflows/ci.yml @refs/heads/main", ".github/workflows/ci.yml\n")]
)


def test_only_a_successful_push_run_on_main_ships(line):
    for name, value in QUIET:
        fake = world()
        result = decide(line, fake, **{name: value})
        assert result["ship"] is False and result["reason"], (name, value)
        assert fake.calls == [], (name, value)  # a run that is not the one is judged by its own facts: GitHub is not even asked
    assert len(QUIET) == 8 + 10 + 5 + 8 + 10 + 9
    # The control: with every fact right the same call ships, so the quiet answers above are about the one fact changed.
    assert decide(line, world())["ship"] is True
    # A fact the workflow did not hand over at all is a fault in the workflow, and is refused loudly rather than read as "quiet".
    for name in ("RUN_EVENT", "RUN_CONCLUSION", "RUN_STATUS", "RUN_BRANCH", "RUN_SHA", "RUN_HEAD_REPOSITORY", "RUN_REPOSITORY",
                 "RUN_WORKFLOW_PATH", "RELEASE_ON_MERGE", "GITHUB_REPOSITORY"):
        trg.refused_with(lambda name=name: decide(line, world(), **{name: None}), "not set" if name != "GITHUB_REPOSITORY" else "repository")
    # The guard runs only as ship.yml on main, woken by a workflow run, as itself: anything else is refused.
    for change, fragment in (({"GITHUB_EVENT_NAME": "push"}, "workflow_run"), ({"GITHUB_EVENT_NAME": "workflow_dispatch"}, "workflow_run"),
                             ({"GITHUB_EVENT_NAME": None}, "workflow_run"), ({"GITHUB_REF": "refs/heads/side"}, "main"),
                             ({"GITHUB_REF": None}, "main"),
                             ({"GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/release.yml@{MAIN}"}, "ship.yml"),
                             ({"GITHUB_WORKFLOW_REF": f"{REPO}/.github/workflows/ship.yml@refs/heads/side"}, "ship.yml"),
                             ({"GITHUB_WORKFLOW_REF": f"MU-other/MU-repo/.github/workflows/ship.yml@{MAIN}"}, "ship.yml"),
                             ({"GITHUB_WORKFLOW_REF": None}, "ship.yml")):
        fake = world()
        trg.refused_with(lambda change=change: decide(line, fake, **change), fragment)
        assert fake.calls == [], change


def test_a_fork_run_named_main_ships_nothing(line):
    """``workflow_run`` also wakes for a fork's pull request and push, with main's rights. A run whose branch is called ``main`` but
    whose commit lives in another repository is not main's run: it is judged by its repository alone, before its commit (which is
    a stranger's text) is read for anything."""
    quiet = 0
    for change in ({"RUN_HEAD_REPOSITORY": "MU-fork/MU-repo"}, {"RUN_HEAD_REPOSITORY": "MU-owner/MU-repo2"},
                   {"RUN_HEAD_REPOSITORY": "mu-owner/mu-repo"}, {"RUN_HEAD_REPOSITORY": ""}, {"RUN_REPOSITORY": "MU-other/MU-repo"},
                   {"RUN_REPOSITORY": ""}, {"RUN_EVENT": "pull_request", "RUN_HEAD_REPOSITORY": "MU-fork/MU-repo"},
                   {"RUN_HEAD_REPOSITORY": "MU-fork/MU-repo", "RUN_SHA": "not a commit; rm -rf /", "RUN_BRANCH": "main"},
                   {"RUN_HEAD_REPOSITORY": "MU-fork/MU-repo", "RUN_SHA": line.bump}):
        fake = world()
        result = decide(line, fake, **change)
        assert result["ship"] is False and "repository" in result["reason"], change
        assert fake.calls == [], change
        quiet += 1
    assert quiet == 9
    assert decide(line, world())["ship"] is True  # the control: the same run from this repository ships


def test_a_version_whose_release_was_deleted_is_never_shipped_again(line):
    """A release pulled back for safety leaves its version on main. Neither the next merge nor a re-run may make it public again:
    the tag stays (nothing can move or delete it), and the version is judged by it as well as by its release."""
    fake = world()
    fake.tag_at("v0.3.0", line.bump)  # the release is gone, the tag is not
    result = decide(line, fake)
    assert result["ship"] is False and "v0.3.0" in result["reason"] and "tag" in result["reason"]
    fake = world()
    fake.annotated_tag_at("v0.3.0", line.bump)
    assert decide(line, fake)["ship"] is False
    fake = world()
    fake.tag_at("v0.3.0", line.first)  # a tag on any commit: the version is taken
    assert decide(line, fake)["ship"] is False
    # A published release for it and no tag (deleted tag cannot be, but a release made another way can): also quiet.
    fake = world()
    fake.add_release("v0.3.0", prerelease=True)
    result = decide(line, fake)
    assert result["ship"] is False and "release" in result["reason"]
    # The question was the tag's by name, and an answer that is neither a tag nor a 404 is not "free": a fault refuses (the words
    # of this answer say "not found", its status says it is a fault).
    fake = world()

    def broken(method, url, headers, body):
        if "git/ref/tags/" in url:
            return trg.rg().Reply(500, {}, b'{"message": "Not Found"}')
        return fake(method, url, headers, body)

    trg.refused_with(lambda: trg.rg().ship_decision(waking(line.bump), line.git, trg.rg().Api(TOKEN, REPO, transport=broken)), "500")
    # Nothing is made for any of it.
    assert fake.mutating_calls() == []


def test_a_withdrawn_version_ships_nothing(line):
    fake = world()
    fake.add_release("v0.3.0", prerelease=True)
    next(iter(fake.releases.values()))["body"] = "Withdrawn: the clean-up box hangs. Use v0.2.0 until the fix.\n"
    result = decide(line, fake)
    assert result["ship"] is False and "v0.3.0" in result["reason"]
    # Withdrawn or not, a published release holds its version; a release of another version, withdrawn, does not.
    fake = world()
    fake.add_release("v0.2.5", prerelease=True)
    next(iter(fake.releases.values()))["body"] = "withdrawn"
    assert decide(line, fake)["ship"] is True


def test_a_release_already_running_for_this_tag_is_not_started_twice(line):
    started = 0
    for status in ("queued", "in_progress", "waiting", "requested", "pending"):
        fake = world()
        fake.release_runs.append(release_run("Release v0.3.0", status=status))
        result = decide(line, fake)
        assert result["ship"] is False and "running" in result["reason"] and "v0.3.0" in result["reason"], status
        started += 1
    assert started == 5
    # One that finished (it failed before its tag was made) does not hold the version: the next version number would be the way, but
    # a person may also start it again, and ship would then be asked for this very commit.
    fake = world()
    fake.release_runs.append(release_run("Release v0.3.0", status="completed", conclusion="failure"))
    assert decide(line, fake)["ship"] is True
    # Every unfinished state is asked for by name (GitHub filters on one status at a time), and nothing is read without a filter.
    asked = {url.split("status=")[1].split("&")[0] for _, url in fake.calls if "release.yml/runs" in url}
    assert asked == {"queued", "in_progress", "waiting", "requested", "pending"}


def test_another_versions_running_release_does_not_hide_this_one(line):
    fake = world()
    for title in ("Release v0.2.9", "Release v0.3.1", "Release v0.3.00", "Release v0.3.0 again", "release v0.3.0", "Release v0.3.0 ",
                  "Ship v0.3.0", "Release v0.30.0", ""):
        fake.release_runs.append(release_run(title))
    fake.release_runs.append(release_run("Release v0.3.0", status="completed", conclusion="success"))
    result = decide(line, fake)
    assert result["ship"] is True and result["tag"] == "v0.3.0"
    # The title is read from the run's display title, not from its name, and only the release workflow's own runs are asked about.
    row = release_run("Release v0.3.0")
    row["name"] = "something else"
    fake.release_runs.append(row)
    assert decide(line, fake)["ship"] is False
    row["display_title"], row["name"] = "something else", "Release v0.3.0"
    assert decide(line, fake)["ship"] is True
    assert all("actions/workflows/release.yml/runs" in url for _, url in fake.calls if "/runs" in url and "/attempts/" not in url)


def test_a_lower_version_is_refused(line):
    for published in ("v0.4.0", "v0.3.1", "v1.0.0"):
        fake = world()
        fake.add_release(published, prerelease=True)
        trg.refused_with(lambda: decide(line, fake), "higher")
        assert fake.mutating_calls() == []
    # A withdrawn higher release counts too: a version number is never reused downward.
    fake = world()
    fake.add_release("v0.4.0", prerelease=True)
    next(iter(fake.releases.values()))["body"] = "Withdrawn."
    trg.refused_with(lambda: decide(line, fake), "higher")
    # Lower and unrelated releases do not stop it.
    fake = world()
    fake.add_release("v0.2.0", prerelease=True)
    fake.add_release("v0.1.0")
    fake.add_release("not-a-version")
    fake.add_release("v0.9.9", draft=True)  # a draft is not published (and a token that cannot write is not shown one)
    assert decide(line, fake)["ship"] is True


def test_a_commit_that_is_not_on_main_is_refused(line, git_env, tmp_path):
    fake = world()
    trg.refused_with(lambda: decide(line, fake, line.side), "not on main")
    for sha in ("abc", "", line.bump.upper(), line.bump + "0", line.bump[:39], " " + line.bump[1:], line.bump + "\n"):
        trg.refused_with(lambda sha=sha: decide(line, fake, sha), "full commit hash")
    with pytest.raises(trg.rg().Refused):  # a full hash that is in no repository
        decide(line, fake, "c" * 40)
    assert fake.calls == []  # judged by git alone, before GitHub is asked anything
    # origin/main missing, and a shallow checkout, cannot tell what is on main: refused.
    trg.git(line.path, git_env, "update-ref", "-d", "refs/remotes/origin/main")
    trg.refused_with(lambda: decide(line, fake), "origin/main is missing")
    trg.git(line.path, git_env, "update-ref", "refs/remotes/origin/main", line.later)
    shallow = tmp_path / "shallow"
    subprocess.run(["git", "clone", "-q", "--depth", "1", line.path.resolve().as_uri(), str(shallow)], env=git_env, check=True,
                   capture_output=True, timeout=120)
    trg.refused_with(lambda: trg.rg().ship_decision(waking(line.later), trg.rg().Git(shallow), trg.api_for(fake)), "shallow")


def test_the_ship_command_starts_the_release_and_nothing_else(line, capsys):
    fake = world()
    with in_repo(line):
        assert trg.run_cli(["ship"], waking(line.bump), line.path, transport=fake) == 0
    assert fake.dispatches == [("release.yml", {"ref": "main", "inputs": {"tag": "v0.3.0", "source": line.bump}})]
    assert "v0.3.0" in capsys.readouterr().out
    # The start is accepted as 200 as well (GitHub may answer with the run's details).
    fake = world()
    fake.dispatch_status = 200
    with in_repo(line):
        assert trg.run_cli(["ship"], waking(line.bump), line.path, transport=fake) == 0
    assert len(fake.dispatches) == 1
    # A run that is not the one, and a merge that did not change the version, are green and say why; nothing is started.
    for change, sha in (({"RUN_EVENT": "pull_request"}, line.bump), ({"RELEASE_ON_MERGE": ""}, line.bump), ({}, line.later)):
        fake = world()
        with in_repo(line):
            assert trg.run_cli(["ship"], waking(sha, **change), line.path, transport=fake) == 0
        assert fake.dispatches == [] and capsys.readouterr().out.strip()
    # A refusal is red, with the reason on stderr and the token nowhere; a start GitHub did not accept is red as well.
    fake = world()
    with in_repo(line):
        assert trg.run_cli(["ship"], waking(line.side, RUN_BRANCH="main"), line.path, transport=fake) == 1
    printed = capsys.readouterr()
    assert "not on main" in printed.err and TOKEN not in printed.err + printed.out and fake.dispatches == []
    for status in (404, 422, 403, 500):
        fake = world()
        fake.dispatch_status = status
        with in_repo(line):
            assert trg.run_cli(["ship"], waking(line.bump), line.path, transport=fake) == 1
        assert str(status) in capsys.readouterr().err
    # The switch is read from the environment, never from the command line.
    assert trg.run_cli(["ship", "on"], waking(line.bump), line.path, transport=world()) == 2
