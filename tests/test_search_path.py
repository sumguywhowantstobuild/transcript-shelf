"""The saved search path, seen without a restart (Task 16b): what a program installed after the tool opened adds to where the
tool looks, added to the tool's own ``PATH`` and never ahead of what is already there. The registry is read through a fake in
every test but the one that proves the real reader is read-only."""

import os
import shutil
import winreg
from pathlib import Path

import pytest

from study_transcriber import captions, proc, search_path


@pytest.fixture(autouse=True)
def own_path(monkeypatch):
    """Every test here changes ``PATH``; this puts it back afterwards (``monkeypatch`` records the old value)."""
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))


def fake(machine: str = "", user: str = ""):
    return lambda: (machine, user)


def entries() -> list[str]:
    return os.environ["PATH"].split(";")


def test_new_entries_are_appended_machine_before_user(monkeypatch):
    monkeypatch.setenv("PATH", r"C:\mu-own\a;C:\mu-own\b")
    added = search_path.refresh(fake(r"C:\mu-machine\one;C:\mu-machine\two", r"C:\mu-user\one;C:\mu-user\two"))
    assert entries() == [r"C:\mu-own\a", r"C:\mu-own\b", r"C:\mu-machine\one", r"C:\mu-machine\two", r"C:\mu-user\one",
                         r"C:\mu-user\two"]
    assert added == [r"C:\mu-machine\one", r"C:\mu-machine\two", r"C:\mu-user\one", r"C:\mu-user\two"]


def test_an_existing_entry_is_never_moved_or_duplicated(monkeypatch):
    monkeypatch.setenv("PATH", r"C:\mu-own\a;C:\Mu-Shared\Bin;C:\mu-own\b")
    before = entries()
    # the same places spelled another way: other letter case, quotes, a trailing backslash or slash, empty parts between
    added = search_path.refresh(fake(r"c:\mu-shared\bin\;;", r'"C:\MU-OWN\A";C:/mu-own/b/;C:\mu-user\new'))
    assert added == [r"C:\mu-user\new"]
    assert entries()[:len(before)] == before  # the tool's own entries keep their place and order
    assert entries() == [*before, r"C:\mu-user\new"]
    # looking again adds nothing and changes nothing
    again = os.environ["PATH"]
    assert search_path.refresh(fake(r"c:\mu-shared\bin\;;", r'"C:\MU-OWN\A";C:/mu-own/b/;C:\mu-user\new')) == []
    assert os.environ["PATH"] == again


def test_a_place_in_both_lists_is_added_once(monkeypatch):
    monkeypatch.setenv("PATH", r"C:\mu-own")
    added = search_path.refresh(fake(r"C:\mu-both", r"c:\MU-BOTH\;C:\mu-user"))
    assert added == [r"C:\mu-both", r"C:\mu-user"]
    assert entries() == [r"C:\mu-own", r"C:\mu-both", r"C:\mu-user"]


def test_an_entry_with_an_unexpanded_percent_is_skipped(monkeypatch):
    monkeypatch.setenv("PATH", r"C:\mu-own")
    added = search_path.refresh(fake(r"%MU_NEVER_SET%\bin;C:\mu-machine", r"C:\mu-%HALF;C:\mu-user"))
    assert added == [r"C:\mu-machine", r"C:\mu-user"]
    assert "%" not in os.environ["PATH"]


def test_an_empty_path_gets_no_leading_separator(monkeypatch):
    monkeypatch.setenv("PATH", "")
    assert search_path.refresh(fake(r"C:\mu-machine", "")) == [r"C:\mu-machine"]
    assert os.environ["PATH"] == r"C:\mu-machine"
    monkeypatch.setenv("PATH", r"C:\mu-own;")  # a trailing separator is not doubled
    search_path.refresh(fake("", r"C:\mu-user"))
    assert os.environ["PATH"] == r"C:\mu-own;C:\mu-user"


def test_nothing_new_leaves_the_path_text_untouched(monkeypatch):
    monkeypatch.setenv("PATH", r"C:\mu-own;;C:\mu-other;")
    assert search_path.refresh(fake(r"C:\mu-own", "")) == []
    assert os.environ["PATH"] == r"C:\mu-own;;C:\mu-other;"


def test_a_failing_reader_adds_nothing_and_raises_nothing(monkeypatch):
    monkeypatch.setenv("PATH", r"C:\mu-own")

    def broken():
        raise OSError("the registry could not be read")

    assert search_path.refresh(broken) == []
    assert os.environ["PATH"] == r"C:\mu-own"

    def odd():
        raise ValueError("an answer of another kind")

    assert search_path.refresh(odd) == []
    # a reader that answers with something that is not two texts adds nothing either
    assert search_path.refresh(lambda: (None, 5)) == []
    assert os.environ["PATH"] == r"C:\mu-own"


def test_the_real_reader_returns_two_texts_and_writes_nothing(monkeypatch):
    def refused(*args, **kwargs):
        raise AssertionError("the registry was written")

    for name in ("SetValue", "SetValueEx", "CreateKey", "CreateKeyEx", "DeleteValue", "DeleteKey", "DeleteKeyEx"):
        monkeypatch.setattr(winreg, name, refused)
    opened: list[tuple] = []
    real_open = winreg.OpenKey

    def recording_open(key, sub_key, reserved=0, access=winreg.KEY_READ):
        opened.append((key, sub_key, access))
        return real_open(key, sub_key, reserved, access)

    monkeypatch.setattr(winreg, "OpenKey", recording_open)
    machine, user = search_path._read_registry()
    assert isinstance(machine, str) and isinstance(user, str)
    assert [(key, sub) for key, sub, _ in opened] == [
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, "Environment")]
    assert all(access == winreg.KEY_READ for _, _, access in opened)  # read access only, nothing to write with
    assert "%" not in machine and "%" not in user  # both are expanded
    assert machine  # every Windows machine has a saved machine path: an empty answer would be a reader that read nothing


class _Key:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_an_expandable_value_is_expanded_and_a_plain_one_is_not(monkeypatch):
    monkeypatch.setenv("MU_ROOT", r"C:\mu-root")
    values = {winreg.HKEY_LOCAL_MACHINE: (r"%MU_ROOT%\machine;C:\mu-plain", winreg.REG_EXPAND_SZ),
              winreg.HKEY_CURRENT_USER: (r"%MU_ROOT%\user", winreg.REG_SZ)}

    class Key(_Key):
        def __init__(self, root):
            self.root = root

    monkeypatch.setattr(winreg, "OpenKey", lambda root, sub, reserved=0, access=0: Key(root))
    monkeypatch.setattr(winreg, "QueryValueEx", lambda key, name: values[key.root])
    machine, user = search_path._read_registry()
    assert machine == r"C:\mu-root\machine;C:\mu-plain"  # REG_EXPAND_SZ: expanded by Windows
    assert user == r"%MU_ROOT%\user"  # REG_SZ: left as it was saved, and refresh() will skip it


def test_a_missing_key_or_value_gives_an_empty_part(monkeypatch):
    def no_key(root, sub, reserved=0, access=0):
        raise FileNotFoundError("no such key")

    monkeypatch.setattr(winreg, "OpenKey", no_key)
    assert search_path._read_registry() == ("", "")

    def no_value(key, name):
        raise FileNotFoundError("no such value")

    monkeypatch.setattr(winreg, "OpenKey", lambda root, sub, reserved=0, access=0: _Key())
    monkeypatch.setattr(winreg, "QueryValueEx", no_value)
    assert search_path._read_registry() == ("", "")
    monkeypatch.setattr(winreg, "QueryValueEx", lambda key, name: (42, winreg.REG_DWORD))  # not text at all
    assert search_path._read_registry() == ("", "")


def test_one_part_failing_does_not_lose_the_other(monkeypatch):
    calls = []

    def open_key(root, sub, reserved=0, access=0):
        calls.append(root)
        if root == winreg.HKEY_LOCAL_MACHINE:
            raise PermissionError("denied")
        return _Key()

    monkeypatch.setattr(winreg, "OpenKey", open_key)
    monkeypatch.setattr(winreg, "QueryValueEx", lambda key, name: (r"C:\mu-user", winreg.REG_SZ))
    assert search_path._read_registry() == ("", r"C:\mu-user")
    assert len(calls) == 2


@pytest.fixture
def a_tool(tmp_path):
    """A program that exists only in a folder nothing lists: a copy of a small Windows program under a made-up name."""
    folder = tmp_path / "mu-installed"
    folder.mkdir()
    source = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "whoami.exe"
    shutil.copy2(source, folder / "mu-tool.exe")
    return folder


def test_a_program_in_a_saved_place_is_found_after_the_refresh_and_by_each_launcher(a_tool, tmp_path):
    assert shutil.which("mu-tool") is None
    with pytest.raises(OSError):
        proc.run(["mu-tool.exe"])  # the tool's own PATH does not hold it yet: the situation of an install after the start
    search_path.refresh(fake(str(a_tool), ""))
    assert shutil.which("mu-tool") is not None
    # a launcher that passes no environment inherits the tool's own, as it is now
    assert proc.run(["mu-tool.exe"], timeout=20).code == 0
    # one that builds its environment from the tool's, at the moment it runs, sees it as well
    assert proc.run(["mu-tool.exe"], env={**os.environ}, timeout=20).code == 0
    watched = proc.run_watched(["mu-tool.exe"], None, None, tmp_path / "err.txt", lambda line: True, stall_seconds=20)
    assert watched.code == 0


def test_the_engine_environment_keeps_its_libs_first_after_a_refresh(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", r"C:\mu-own")
    search_path.refresh(fake(r"C:\mu-machine", ""))
    engine = tmp_path / "mu-engine"
    env = captions.engine_env(os.environ, engine, "cpu")
    parts = env["PATH"].split(";")
    assert parts[0] == str(engine / "libs") and parts[1:] == [r"C:\mu-own", r"C:\mu-machine"]


def test_each_launcher_builds_its_environment_when_it_runs(monkeypatch, tmp_path):
    """The git helpers copy ``os.environ`` at the moment of the call, never a copy kept from an earlier time."""
    from study_transcriber import commit, repo, setup_steps

    monkeypatch.setenv("PATH", r"C:\mu-own")
    seen: list[dict] = []

    def git(cmd, env=None, cwd=None, timeout=None, **kw):
        seen.append(dict(env or {}))
        return proc.Result(0, str(tmp_path) + "\n", "")

    folder = tmp_path / "mu-folder"
    folder.mkdir()
    search_path.refresh(fake(r"C:\mu-installed-later", ""))  # an install after the tool started, seen only now
    commit._git(git, folder, ["status"], 5)
    setup_steps._git(git, folder, "status")
    setup_steps.git_identity_missing(tmp_path / "mu-home", git=git)
    repo._library_problem(folder, git)
    assert len(seen) == 5  # one each, and the identity check asks twice
    for env in seen:
        assert r"C:\mu-installed-later" in env["PATH"].split(";")
