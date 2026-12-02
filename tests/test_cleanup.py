"""``remove_run`` and ``sweep``: the only places that delete a run folder, and the guard that keeps them inside
``<home>\\runs``. Every folder here is made under pytest's ``tmp_path``; ages are set with ``os.utime`` (never by waiting)."""

import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

from study_transcriber import cleanup
from study_transcriber.cleanup import is_run_folder_name, remove_run, sweep
from study_transcriber.line import FAILED, IN_PROGRESS, WAITING, FiledNote
from study_transcriber.linestore import DONE, LineStore

WINDOWS = sys.platform == "win32"
DAY = 24 * 60 * 60
NOW = 1_800_000_000.0  # a made-up "now"; every age below is counted back from it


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
    mine, other = run_folder(home, "1-20261101-100002"), run_folder(home, "2-20261101-100002")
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
    make_junction(home / "runs" / "1-20261101-100001", precious)
    assert remove_run(home, str(home / "runs" / "1-20261101-100001")) is False
    assert (precious / "keep.txt").read_text() == "keep me"


def test_a_runs_folder_that_is_itself_a_junction_is_refused(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    real_runs = tmp_path / "elsewhere"
    real_runs.mkdir()
    (real_runs / "1-20261101-100002").mkdir()
    (real_runs / "1-20261101-100002" / "audio.mp3").write_bytes(b"sound")
    make_junction(home / "runs", real_runs)
    assert remove_run(home, str(home / "runs" / "1-20261101-100002")) is False
    assert (real_runs / "1-20261101-100002" / "audio.mp3").is_file()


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


# -- sweep -----------------------------------------------------------------------------------------------------


def aged(folder: Path, days: float, now: float = NOW) -> Path:
    """Give ``folder`` the modification time it would have if it were ``days`` old at ``now``. Set last: adding or
    removing something directly inside a folder changes its time."""
    stamp = now - days * DAY
    os.utime(folder, (stamp, stamp))
    return folder


def now_when_link_is(link: Path, days: float) -> float:
    """Windows cannot set a junction's own time (``os.utime`` has no ``follow_symlinks=False`` there), so a test picks the
    ``now`` at which the link, made a moment ago, is ``days`` old."""
    return os.lstat(link).st_mtime + days * DAY


def tree(root: Path) -> list[str]:
    """Every path under ``root``, links listed but never entered (a junction's target is read as its own folder)."""
    found: list[str] = []

    def walk(folder: Path) -> None:
        for entry in sorted(os.scandir(folder), key=lambda e: e.name):
            path = Path(entry.path)
            found.append(path.relative_to(root).as_posix())
            if not cleanup._is_link(path) and entry.is_dir(follow_symlinks=False):
                walk(path)

    walk(root)
    return found


def test_sweep_removes_old_unreferenced(home):
    old = aged(run_folder(home, "1-20261101-100000"), 8)
    assert sweep(home / "runs", set(), NOW) == [old]
    assert not old.exists() and (home / "runs").is_dir()


def test_sweep_removes_what_is_in_the_old_folder_and_returns_every_folder_it_removed(home):
    first, second = aged(run_folder(home, "1-20261101-100002"), 9), aged(run_folder(home, "2-20261101-100002"), 30)
    assert sorted(sweep(home / "runs", set(), NOW)) == [first, second]
    assert list((home / "runs").iterdir()) == []


def test_sweep_keeps_old_referenced(home):
    """A link that was stopped twice sits in the line for good (an interrupted link); its folder, a month old, stays."""
    line = LineStore(home / "line.db")
    try:
        make_link(line, 1, IN_PROGRESS, None)
        line.recover()  # the first stop: back in the line, marked interrupted
        folder = aged(run_folder(home, "1-20261101-100000"), 30)
        line.set_run_dir(1, str(folder))
        (waiting,) = line.snapshot().waiting
        assert waiting.interrupted == 1 and waiting.run_dir == str(folder)
        other = aged(run_folder(home, "2-20261101-100000"), 30)
        assert sweep(home / "runs", line.run_dirs_to_keep(), NOW) == [other]
    finally:
        line.close()
    assert (folder / "audio.mp3").is_file() and not other.exists()


def test_sweep_keeps_new(home):
    young = {days: aged(run_folder(home, f"{number}-20261101-100010"), days)  # exactly 7 is not older than 7
             for number, days in enumerate((0, 1, 6.9, 7), start=1)}
    older = aged(run_folder(home, "5-20261101-100010"), 7 + 1 / DAY)
    assert sweep(home / "runs", set(), NOW) == [older]
    assert all((folder / "audio.mp3").is_file() for folder in young.values())


TOOL_NAMES = ["7-20261101-100000", "7-20261101-100000-2", "7-20261101-100000-99", "setup-clip-0123456789ab"]
OTHER_NAMES = ["my-notes", "Notes", "1-old", "20261101-100000", "1-20261101-100000-1", "1-20261101-100000-100",
               "1-20261101-100000-02", "x1-20261101-100000", "1-20261101-1000000", "1-2026110-100000",
               "١-20261101-100000", "setup-clip-0123456789a", "setup-clip-0123456789abc", "setup-clip-ABCDEF012345",
               "setup-clip-0123456789xy", "setup-clip-", "1-20261101-100000\n"]


def test_sweep_removes_only_folders_named_as_the_tool_names_them(home, tmp_path):
    """An old folder of someone's notes inside ``runs`` is not a run folder: it stays, whatever its age."""
    precious = outside_folder(tmp_path)
    stray_link = home / "runs" / "my-link"
    make_junction(stray_link, precious)
    now = now_when_link_is(stray_link, 30)  # the link is old too, so only its name keeps it
    mine = [aged(run_folder(home, name), 30, now) for name in TOOL_NAMES]
    strays = []
    for name in OTHER_NAMES:
        if name.endswith("\n") and WINDOWS:
            continue  # Windows cannot make that name at all
        folder = home / "runs" / name
        folder.mkdir()
        (folder / "idea.md").write_text("a note of mine")
        strays.append(aged(folder, 30, now))
    assert len(strays) >= 10 and len(mine) == 4
    removed = sweep(home / "runs", set(), now)
    assert sorted(removed) == sorted(mine) and all(not folder.exists() for folder in mine)
    assert all((folder / "idea.md").read_text() == "a note of mine" for folder in strays)
    assert os.path.lexists(stray_link) and (precious / "keep.txt").is_file()  # a link with another name stays too


def test_a_junction_named_as_a_run_folder_goes_and_one_named_otherwise_stays(home, tmp_path):
    precious = outside_folder(tmp_path)
    ours, theirs = home / "runs" / "3-20261101-100000", home / "runs" / "my-link"
    make_junction(ours, precious)
    make_junction(theirs, precious)
    now = max(now_when_link_is(ours, 8), now_when_link_is(theirs, 8))
    assert sweep(home / "runs", set(), now) == [ours]
    assert os.path.lexists(theirs) and not os.path.lexists(ours) and (precious / "keep.txt").is_file()


def test_the_names_the_tool_makes_are_the_names_the_sweep_removes(home):
    """The sweep's name check and the places that make run folders cannot drift apart: a name ``_new_run_dir`` makes (also
    the second and later in one second) and the setup clip's name must both pass it."""
    from study_transcriber import worker

    made = [worker._new_run_dir(home, 12).name for _ in range(3)]
    assert len(set(made)) == 3 and all(is_run_folder_name(name) for name in made), made
    assert not any(is_run_folder_name(name) for name in OTHER_NAMES)


def test_sweep_uses_the_age_it_is_given(home):
    two_days = aged(run_folder(home, "1-20261101-100002"), 2)
    assert sweep(home / "runs", set(), NOW) == [] and two_days.is_dir()
    assert sweep(home / "runs", set(), NOW, max_age_days=1) == [two_days] and not two_days.exists()


def test_sweep_ignores_files_outside_runs(home, tmp_path):
    old_file = home / "runs" / "note.txt"
    old_file.write_text("a plain file in runs")
    aged(old_file, 30)
    sibling = home / "other"
    sibling.mkdir()
    (sibling / "x.txt").write_text("x")
    aged(sibling, 30)
    for stray in (home / "line.db", home / "settings.env"):
        stray.write_text("data")
        aged(stray, 30)
    precious = aged(outside_folder(tmp_path), 30)
    removed = aged(run_folder(home, "1-20261101-100000"), 30)  # so the sweep has something to do, or the test proves nothing
    before = tree(tmp_path)
    assert sweep(home / "runs", set(), NOW) == [removed]
    assert tree(tmp_path) == [p for p in before if p != "home/runs/1-20261101-100000" and not p.startswith("home/runs/1-20261101-100000/")]
    assert old_file.read_text() == "a plain file in runs" and (precious / "keep.txt").read_text() == "keep me"
    assert (sibling / "x.txt").is_file()


def test_sweep_looks_only_at_the_direct_children_of_runs(home):
    """A run folder is kept whole or removed whole: what is inside it is never judged on its own."""
    folder = run_folder(home, "1-20261101-100003")
    stamp = NOW - 30 * DAY
    for inner in (folder / "audio.mp3", folder / "engine-1", folder / "engine-1" / "out.txt"):
        os.utime(inner, (stamp, stamp))
    aged(folder, 1)
    assert sweep(home / "runs", set(), NOW) == []
    assert sorted(p.name for p in folder.iterdir()) == ["audio.mp3", "engine-1"]


def test_sweep_never_follows_a_junction(home, tmp_path):
    precious = outside_folder(tmp_path)
    link = home / "runs" / "1-20261101-100001"
    make_junction(link, precious)  # a junction directly in runs, pointing elsewhere
    now = now_when_link_is(link, 8)
    assert sweep(home / "runs", set(), now) == [link]
    assert not os.path.lexists(link)  # the link is gone ...
    assert (precious / "keep.txt").read_text() == "keep me"  # ... and what it pointed to is not touched


def test_a_new_junction_is_kept_like_a_new_folder(home, tmp_path):
    precious = outside_folder(tmp_path)
    link = home / "runs" / "1-20261101-100001"
    make_junction(link, precious)
    assert sweep(home / "runs", set(), now_when_link_is(link, 1)) == [] and os.path.lexists(link)
    assert (precious / "keep.txt").is_file()


def test_a_junction_in_the_keep_set_is_kept_however_old(home, tmp_path):
    precious = outside_folder(tmp_path)
    link = home / "runs" / "1-20261101-100001"
    make_junction(link, precious)
    assert sweep(home / "runs", {link}, now_when_link_is(link, 30)) == [] and os.path.lexists(link)


def test_a_junction_to_another_run_folder_is_removed_alone(home):
    target = run_folder(home, "1-20261101-100004")
    link = home / "runs" / "2-20261101-100001"
    make_junction(link, target)
    now = now_when_link_is(link, 8)
    aged(target, 1, now)  # the real folder is young at that moment
    assert sweep(home / "runs", set(), now) == [link]
    assert not os.path.lexists(link) and (target / "audio.mp3").is_file()


def test_a_runs_folder_that_is_itself_a_junction_has_nothing_removed(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    real_runs = tmp_path / "elsewhere"
    real_runs.mkdir()
    old = real_runs / "1-20261101-100002"
    old.mkdir()
    (old / "audio.mp3").write_bytes(b"sound")
    aged(old, 30)
    make_junction(home / "runs", real_runs)
    assert sweep(home / "runs", set(), NOW) == []
    assert (old / "audio.mp3").is_file()


def test_a_runs_folder_that_is_missing_or_is_a_file_removes_nothing_and_raises_nothing(tmp_path):
    assert sweep(tmp_path / "never-made", set(), NOW) == []
    not_a_folder = tmp_path / "runs"
    not_a_folder.write_text("a file")
    assert sweep(not_a_folder, set(), NOW) == [] and not_a_folder.read_text() == "a file"
    assert sweep(tmp_path / "bad\x00name", set(), NOW) == []


def test_sweep_never_removes_runs_itself(home):
    aged(home / "runs", 30)
    assert sweep(home / "runs", set(), NOW) == [] and (home / "runs").is_dir()


@pytest.mark.parametrize("spelling", ["dotdot", "relative", "upper"])
def test_the_keep_set_is_compared_by_a_normalized_form(home, tmp_path, monkeypatch, spelling):
    """``run_dir`` is stored as a string, written however the worker made it: the same folder written another way (with
    a ``..``, relative to where the tool runs, in other letter case on Windows) is still the one to keep."""
    if spelling == "upper" and not WINDOWS:
        pytest.skip("paths are case-sensitive here")
    kept = aged(run_folder(home, "1-20261101-100005"), 30)
    other = aged(run_folder(home, "2-20261101-100005"), 30)
    written = {
        "dotdot": home / "runs" / "other-name" / ".." / "1-20261101-100005",
        "relative": Path(os.path.relpath(kept, tmp_path)),
        "upper": Path(str(kept).upper()),
    }[spelling]
    monkeypatch.chdir(tmp_path)
    assert sweep(home / "runs", {written}, NOW) == [other]
    assert kept.is_dir()


def test_an_entry_of_the_keep_set_that_is_not_a_run_folder_keeps_nothing_else(home):
    old = aged(run_folder(home, "1-20261101-100000"), 30)
    assert sweep(home / "runs", {home, home / "runs", Path("."), Path("nowhere")}, NOW) == [old]


def test_one_folder_that_will_not_go_does_not_stop_the_others(home, monkeypatch):
    first, stuck, last = (aged(run_folder(home, name), 30) for name in ("1-20261101-100002", "2-20261101-100006", "3-20261101-100006"))
    real = cleanup.shutil.rmtree

    def rmtree(path, *args, **kwargs):
        if Path(path).name == "2-20261101-100006":
            raise PermissionError("in use")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(cleanup.shutil, "rmtree", rmtree)
    assert sorted(sweep(home / "runs", set(), NOW)) == [first, last]
    assert stuck.is_dir() and not first.exists() and not last.exists()


def test_a_folder_that_is_only_partly_removed_is_not_reported_as_removed(home, monkeypatch):
    folder = aged(run_folder(home, "1-20261101-100007"), 30)
    monkeypatch.setattr(cleanup.shutil, "rmtree", lambda path, *args, **kwargs: None)  # a file in use: nothing went
    assert sweep(home / "runs", set(), NOW) == [] and folder.is_dir()


def test_a_listing_that_fails_removes_nothing_and_raises_nothing(home, monkeypatch):
    aged(run_folder(home, "1-20261101-100000"), 30)

    def broken(path):
        raise PermissionError("no listing")

    monkeypatch.setattr(cleanup.os, "scandir", broken)
    assert sweep(home / "runs", set(), NOW) == []


def test_sweep_over_many_random_runs_folders_removes_exactly_the_old_unreferenced_real_ones(tmp_path):
    """Random mixes of old and young folders, plain files, kept and unkept names, and sometimes a junction to a folder
    outside: what goes is exactly the old, unreferenced run folders and junction; everything else, outside included, is
    as it was."""
    rng = random.Random(23)
    removed_total = kept_total = links_removed = links_kept = 0
    for case in range(40):
        root = tmp_path / f"case{case}"
        home = root / "home"
        runs = home / "runs"
        runs.mkdir(parents=True)
        precious = outside_folder(root)
        link = runs / "9-20261101-100008" if rng.random() < 0.3 else None
        link_old = rng.random() < 0.5
        link_kept = rng.random() < 0.3
        if link is not None:
            make_junction(link, precious)
        now = now_when_link_is(link, 8 if link_old else 1) if link is not None else NOW
        expected, keep = [], set()
        for number in range(rng.randint(2, 8)):
            name = f"{number}-20261101-100009"
            old, referenced = rng.random() < 0.5, rng.random() < 0.4
            if rng.random() < 0.2:  # a plain file: never touched, however old
                (runs / name).write_text("x")
                aged(runs / name, 30, now)
                continue
            aged(run_folder(home, name), 8 + number if old else 1 + number / 10, now)
            if referenced:
                keep.add(runs / name)
            if old and not referenced:
                expected.append(runs / name)
        if link is not None:
            if link_kept:
                keep.add(link)
            if link_old and not link_kept:
                expected.append(link)
        before = tree(root)
        got = sweep(runs, keep, now)
        gone = [p.relative_to(root).as_posix() for p in expected]
        assert sorted(got) == sorted(expected), case
        assert tree(root) == [p for p in before if not any(p == g or p.startswith(g + "/") for g in gone)], case
        assert (precious / "keep.txt").read_text() == "keep me", case
        removed_total += len(expected)
        kept_total += sum(1 for p in runs.iterdir() if p.is_dir() and not cleanup._is_link(p))
        if link is not None:
            links_removed += link in expected
            links_kept += link not in expected
    assert removed_total >= 30 and kept_total >= 30  # the mix really has both kinds of entry,
    assert links_removed >= 2 and links_kept >= 2  # and both kinds of junction


# -- what the line says to keep ----------------------------------------------------------------------------------


@pytest.fixture
def line(home):
    store = LineStore(home / "line.db")
    yield store
    store.close()


def make_link(line: LineStore, number: int, state: str, run_dir: str | None) -> None:
    """Link ``number`` (ids run 1, 2, 3 ... in the order they are made) taken to ``state``, its run folder recorded."""
    line.add(f"https://made-up.invalid/{number}", "")
    if state != WAITING:
        assert line.next(only=number).id == number
    if state == FAILED:
        line.fail(number, "write", "made-up failure")
    if run_dir is not None:
        line.set_run_dir(number, run_dir)


def filed(number: int, captions: str | None, filing_id: int | None = -1) -> FiledNote:
    """The row ``done`` files for link ``number`` (its ``filing_id`` is the link's id unless another is given)."""
    return FiledNote(f"youtube/made-up-{number}.md", "Made-up", "youtube", (), NOW, None,
                     number if filing_id == -1 else filing_id, captions)


def states(line: LineStore) -> dict[int, str]:
    return dict(line._conn().execute("SELECT id, state FROM links"))


def test_the_keep_set_holds_the_folders_of_links_that_are_not_finished(home, line):
    runs = home / "runs"
    for number, state in enumerate((WAITING, IN_PROGRESS, FAILED), start=1):
        make_link(line, number, state, str(runs / f"{number}-x"))
    make_link(line, 4, IN_PROGRESS, str(runs / "4-done-no-filed-row"))
    line.done(4)  # a duplicate or a deleted outcome files no row
    make_link(line, 5, IN_PROGRESS, str(runs / "5-done-kept"))
    line.done(5, filed(5, "kept"))
    make_link(line, 6, IN_PROGRESS, str(runs / "6-done-short"))
    line.done(6, filed(6, "short"))
    make_link(line, 7, IN_PROGRESS, str(runs / "7-done-no-result-yet"))
    line.done(7, filed(7, None))
    assert states(line) == {1: WAITING, 2: IN_PROGRESS, 3: FAILED, 4: DONE, 5: DONE, 6: DONE, 7: DONE}
    assert line.run_dirs_to_keep() == {runs / "1-x", runs / "2-x", runs / "3-x", runs / "7-done-no-result-yet"}


def test_a_link_without_a_recorded_folder_adds_nothing(home, line):
    make_link(line, 1, WAITING, None)
    make_link(line, 2, FAILED, "")
    make_link(line, 3, IN_PROGRESS, str(home / "runs" / "3-x"))
    assert states(line) == {1: WAITING, 2: FAILED, 3: IN_PROGRESS}
    assert line.run_dirs_to_keep() == {home / "runs" / "3-x"}  # no empty path (which would read as ".") in the set


def test_done_hands_back_the_run_folder_the_row_records(home, line):
    make_link(line, 1, IN_PROGRESS, str(home / "runs" / "1-20261101-100000"))
    make_link(line, 2, IN_PROGRESS, None)
    make_link(line, 3, IN_PROGRESS, str(home / "runs" / "3-20261101-100000"))
    assert line.done(1, filed(1, "kept")) == str(home / "runs" / "1-20261101-100000")
    assert line.done(2) is None  # no folder recorded
    assert line.done(3) == str(home / "runs" / "3-20261101-100000")
    assert states(line) == {1: DONE, 2: DONE, 3: DONE}


@pytest.mark.parametrize("state", [WAITING, IN_PROGRESS, FAILED])
def test_a_saved_copy_keeps_its_folder_when_no_folder_is_recorded(home, line, state):
    """Both retry routes take the folder from the audio's parent when the row has no ``run_dir``: an old folder holding the
    only copy of a download or a dropped file is not unreferenced."""
    folder = aged(run_folder(home, "1-20261101-100000"), 30)
    make_link(line, 1, state, None)
    line.set_audio(1, str(folder / "audio.mp3"))
    assert line.run_dirs_to_keep() == {folder}
    assert sweep(home / "runs", line.run_dirs_to_keep(), NOW) == [] and (folder / "audio.mp3").is_file()


def test_a_finished_links_audio_keeps_nothing(home, line):
    folder = aged(run_folder(home, "1-20261101-100000"), 30)
    make_link(line, 1, IN_PROGRESS, None)
    line.set_audio(1, str(folder / "audio.mp3"))
    line.done(1, filed(1, "kept"))
    assert line.run_dirs_to_keep() == set()


def test_an_empty_line_keeps_nothing(line):
    assert line.run_dirs_to_keep() == set()


def test_a_filed_row_holds_only_the_folder_of_its_own_link(home, line):
    runs = home / "runs"
    make_link(line, 1, IN_PROGRESS, str(runs / "1-x"))
    line.done(1, filed(1, "kept"))
    make_link(line, 2, IN_PROGRESS, str(runs / "2-x"))
    line.done(2, filed(2, None))  # a newer row without a result: it holds link 2's folder and no other
    make_link(line, 3, IN_PROGRESS, str(runs / "3-x"))
    line.done(3, filed(3, "kept", filing_id=99))  # a row filed under another id says nothing about link 3
    make_link(line, 4, IN_PROGRESS, str(runs / "4-x"))
    line.done(4, filed(4, None, filing_id=None))  # a row from before ids were recorded matches no link
    assert line.run_dirs_to_keep() == {runs / "2-x"}


def test_run_kept_until_captions_result_recorded(home, line):
    folder = aged(run_folder(home, "1-20261101-100000"), 30)
    make_link(line, 1, IN_PROGRESS, str(folder))
    line.done(1, filed(1, None))  # the note is filed, the result of keeping its subtitles is not recorded yet
    assert sweep(home / "runs", line.run_dirs_to_keep(), NOW) == [] and folder.is_dir()
    with line._write() as c:  # the result is recorded
        c.execute("UPDATE filed SET captions = 'kept' WHERE filing_id = 1")
    assert sweep(home / "runs", line.run_dirs_to_keep(), NOW) == [folder] and not folder.exists()
