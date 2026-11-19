"""``remove_run``: the one place that deletes a run folder, and the guard that keeps it inside ``<home>\\runs``."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from study_transcriber import cleanup
from study_transcriber.cleanup import remove_run

WINDOWS = sys.platform == "win32"


def make_junction(link: Path, target: Path) -> None:
    """A junction on Windows (``cmd`` is only asked there); a symbolic link where one cannot be made and elsewhere."""
    if WINDOWS:
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        if made.returncode == 0:
            return
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        pytest.skip("neither a junction nor a symbolic link could be made here")


@pytest.mark.skipif(not WINDOWS, reason="a junction is a Windows kind of link")
def test_the_helper_makes_a_real_junction_on_windows(tmp_path):
    (tmp_path / "target").mkdir()
    make_junction(tmp_path / "link", tmp_path / "target")
    assert os.path.isjunction(tmp_path / "link") and not os.path.islink(tmp_path / "link")


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    (path / "runs").mkdir(parents=True)
    return path


def run_folder(home: Path, name: str = "1-20261119-100000") -> Path:
    folder = home / "runs" / name
    folder.mkdir()
    (folder / "audio.mp3").write_bytes(b"sound")
    (folder / "engine-1").mkdir()
    (folder / "engine-1" / "out.txt").write_text("words")
    return folder


def outside_folder(tmp_path: Path) -> Path:
    """A folder that must never lose anything, with a file in it (an empty one proves nothing)."""
    folder = tmp_path / "precious"
    folder.mkdir()
    (folder / "keep.txt").write_text("keep me")
    return folder


def test_a_folder_directly_under_runs_is_removed_with_what_is_in_it(home):
    folder = run_folder(home)
    assert remove_run(home, str(folder)) is True
    assert not folder.exists() and (home / "runs").is_dir()


def test_the_other_run_folders_stay(home):
    mine, other = run_folder(home, "1-a"), run_folder(home, "2-b")
    assert remove_run(home, str(mine)) is True
    assert other.is_dir() and (other / "audio.mp3").is_file()


def test_nothing_recorded_or_a_missing_folder_is_refused(home):
    assert remove_run(home, None) is False
    assert remove_run(home, "") is False
    assert remove_run(home, str(home / "runs" / "never-made")) is False


@pytest.mark.parametrize("where", ["home", "runs", "sibling", "nested", "dotdot", "file", "outside"])
def test_remove_run_refuses_outside_runs(home, tmp_path, where):
    folder = run_folder(home)
    sibling = home / "other"
    sibling.mkdir()
    (sibling / "x.txt").write_text("x")
    precious = outside_folder(tmp_path)
    target = {
        "home": home,
        "runs": home / "runs",
        "sibling": sibling,
        "nested": folder / "engine-1",  # inside a run folder, not directly under runs
        "dotdot": home / "runs" / folder.name / ".." / ".." / "other",
        "file": folder / "audio.mp3",
        "outside": precious,
    }[where]
    before = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    assert before  # a check that looks at nothing proves nothing
    assert remove_run(home, str(target)) is False
    assert sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*")) == before


def test_a_relative_path_is_resolved_before_it_is_judged(home, tmp_path, monkeypatch):
    elsewhere = outside_folder(tmp_path)
    monkeypatch.chdir(tmp_path)
    assert remove_run(home, "precious") is False and (elsewhere / "keep.txt").is_file()


def test_remove_run_never_follows_a_junction(home, tmp_path):
    folder = run_folder(home)
    precious = outside_folder(tmp_path)
    make_junction(folder / "linked", precious)  # a junction inside the run folder, pointing elsewhere
    assert remove_run(home, str(folder)) is True
    assert not folder.exists()
    assert (precious / "keep.txt").read_text() == "keep me"  # the target's contents stay


def test_a_run_folder_that_is_itself_a_junction_is_refused(home, tmp_path):
    precious = outside_folder(tmp_path)
    make_junction(home / "runs" / "1-linked", precious)
    assert remove_run(home, str(home / "runs" / "1-linked")) is False
    assert (precious / "keep.txt").read_text() == "keep me"


def test_a_runs_folder_that_is_itself_a_junction_is_refused(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    real_runs = tmp_path / "elsewhere"
    real_runs.mkdir()
    (real_runs / "1-a").mkdir()
    (real_runs / "1-a" / "audio.mp3").write_bytes(b"sound")
    make_junction(home / "runs", real_runs)
    assert remove_run(home, str(home / "runs" / "1-a")) is False
    assert (real_runs / "1-a" / "audio.mp3").is_file()


def test_many_odd_paths_only_ever_remove_a_folder_directly_under_runs(tmp_path):
    """Random paths built from names, ``.`` and ``..`` around a small tree: a folder goes only when, written out in
    full, it is one of the run folders; everything else in the tree is still there afterwards."""
    import random

    rng = random.Random(7)
    parts = ["runs", "..", ".", "a", "b", "other", "home", "deep"]
    removed = refused = 0
    for case in range(300):
        root = tmp_path / f"case{case}"
        home = root / "home"
        for folder in ("runs/a", "runs/b", "runs/a/deep", "other", "other/deep"):
            (home / folder).mkdir(parents=True)
            (home / folder / "f.txt").write_text(folder)
        tree = sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
        base = rng.choice(["", "runs", "runs/a", "runs/b", "other", "runs/a/deep"])
        text = "/".join([str(home)] + ([base] if base else []) + [rng.choice(parts) for _ in range(rng.randint(0, 3))])
        resolved = Path(os.path.normpath(text))
        allowed = resolved.parent == home / "runs" and (resolved / "f.txt").is_file()
        outcome = remove_run(home, text)
        after = sorted(p.relative_to(root).as_posix() for p in root.rglob("*"))
        if allowed:
            assert outcome is True and not resolved.exists(), text
            assert after == [p for p in tree if p != resolved.relative_to(root).as_posix()
                             and not p.startswith(resolved.relative_to(root).as_posix() + "/")], text
            removed += 1
        else:
            assert outcome is False and after == tree, text
            refused += 1
    assert removed >= 10 and refused >= 100  # the mix really has both kinds of path


def test_an_error_while_removing_is_swallowed(home, monkeypatch):
    folder = run_folder(home)

    def broken(*args, **kwargs):
        raise PermissionError("in use")

    monkeypatch.setattr(cleanup.shutil, "rmtree", broken)
    assert remove_run(home, str(folder)) is False
    assert folder.is_dir()


def test_a_path_that_cannot_be_read_is_refused(home):
    assert remove_run(home, "bad\x00name") is False
