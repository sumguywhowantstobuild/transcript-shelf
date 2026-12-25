"""The copied temp repo is as good as one git made, and a whole run in one process is refused."""

import subprocess
from types import SimpleNamespace

import pytest

from repo_original import RepoCopies, git, make_repo
from transcript_shelf.repo import MARKER

KINDS = [("README.md", "transcripts\n"), (MARKER, "")]


def facts(repo) -> dict:
    """What a test can see of a repo, without the commit's own time (and so its id)."""
    config = dict(line.split("=", 1) for line in git(repo, "config", "--local", "--list").stdout.splitlines())
    config.pop("core.hookspath")  # a folder beside the repo git made: checked on its own
    return {
        "status": git(repo, "status", "--porcelain").stdout,
        "commits": git(repo, "log", "--format=%an <%ae> %s %T").stdout,
        "branch": git(repo, "symbolic-ref", "HEAD").stdout,
        "files": {p.name: p.read_bytes() for p in repo.iterdir() if p.is_file()},
        "config": config,
    }


@pytest.mark.parametrize("name, text", KINDS)
def test_a_copy_is_what_git_makes(tmp_path, repo_copy, name, text):
    copy = repo_copy(tmp_path / "copy", name, text)
    seen = facts(copy)
    assert seen == facts(make_repo(tmp_path / "made", name, text))
    assert seen["status"] == "" and len(seen["commits"].splitlines()) == 1
    assert seen["commits"].startswith("Test <test@example.invalid> first ") and list(seen["files"]) == [name]
    git(copy, "fsck", "--strict")


def test_no_hook_runs_in_a_copy(tmp_path, repo_copy):
    """Neither the machine's own hooks nor one of git's samples: the path is set, and nothing is there."""
    copy = repo_copy(tmp_path / "copy")
    hooks = git(copy, "config", "--local", "core.hooksPath").stdout.strip()
    assert hooks and not (copy / hooks).exists() and not (copy / ".git" / "hooks").exists()


def test_a_copy_shares_nothing_with_the_next_one(tmp_path, repo_copy):
    first = repo_copy(tmp_path / "first")
    (first / "README.md").write_text("changed\n", encoding="utf-8")
    git(first, "commit", "-q", "-a", "-m", "second")
    git(first, "config", "user.name", "Somebody")
    second = repo_copy(tmp_path / "second")
    assert facts(second) == facts(make_repo(tmp_path / "made"))


def test_git_makes_each_kind_once(tmp_path, monkeypatch):
    folders, inits, real = iter([tmp_path / "a", tmp_path / "b"]), [], subprocess.run

    def new_folder():
        folder = next(folders)
        folder.mkdir()
        return folder

    def counted(argv, **kwargs):
        if argv[:2] == ["git", "init"]:
            inits.append(argv[-1])
        return real(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", counted)
    copies = RepoCopies(new_folder)
    for number, (name, text) in enumerate(KINDS * 2):
        copies(tmp_path / f"copy-{number}", name, text)
    assert inits == [str(tmp_path / "a" / "original"), str(tmp_path / "b" / "original")]


# ---- a whole run in one process --------------------------------------------------------------------------------------


def config(xdist=True, worker=False, **options):
    """The parts of pytest's config the refusal reads; the defaults are a plain ``pytest`` with xdist installed."""
    given = {"numprocesses": None, "dist": "no", "collectonly": False, "showfixtures": False,
             "show_fixtures_per_test": False, "setupplan": False, **options}
    made = SimpleNamespace(option=SimpleNamespace(**given),
                           pluginmanager=SimpleNamespace(hasplugin=lambda name: xdist and name == "xdist"))
    if worker:
        made.workerinput = {}
    return made


def test_a_whole_run_that_names_no_number_of_processes_is_refused():
    from conftest import WHOLE_RUN, refuse_a_slow_whole_run

    with pytest.raises(pytest.UsageError) as refused:
        refuse_a_slow_whole_run(config(), WHOLE_RUN)
    assert "-n auto" in str(refused.value) and "-n 0" in str(refused.value)
    refuse_a_slow_whole_run(config(), WHOLE_RUN - 1)  # part of the suite: one file, or a few


def test_pytest_asks_before_the_first_test_runs():
    """Through the hook pytest calls, with a plain number: the suite has far more tests than this."""
    from conftest import pytest_collection_finish

    with pytest.raises(pytest.UsageError):
        pytest_collection_finish(SimpleNamespace(config=config(), items=[None] * 5000))


@pytest.mark.parametrize("allowed", [
    {"numprocesses": 16, "dist": "load"},  # -n auto
    {"numprocesses": 0},  # -n 0: one process, asked for by name
    {"dist": "load"},  # --dist load --tx ...
    {"xdist": False},  # -p no:xdist, as check.py --serial runs it
    {"worker": True},  # one of xdist's own processes
    {"collectonly": True},  # listing runs nothing
    {"showfixtures": True}, {"show_fixtures_per_test": True}, {"setupplan": True},  # nor do these
])
def test_every_other_whole_run_goes_on(allowed):
    from conftest import WHOLE_RUN, refuse_a_slow_whole_run

    refuse_a_slow_whole_run(config(**allowed), WHOLE_RUN * 3)
