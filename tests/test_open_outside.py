"""Opening the person's own apps outside the tool's job: what may be opened (``opener.allowed``), how it is started
(``proc.open_outside``) and the helper that does it (``opener.main``)."""

import random
import string
import subprocess
import sys
import time
from pathlib import Path

import pytest

from study_transcriber import opener, proc


@pytest.fixture
def note(tmp_path):
    path = tmp_path / "youtube" / "2026-11-19-a-talk-abc.md"
    path.parent.mkdir()
    path.write_text("x", encoding="utf-8")
    return path


# -- allowed -------------------------------------------------------------------------------------


@pytest.mark.parametrize("target", [
    "https://github.com/a/b", "HTTPS://Example.com/x?y=1#z", "obsidian://open?vault=transcripts&file=a%2Fb",
    "OBSIDIAN://open?vault=x", "https://" + "a" * 2040,
])
def test_allowed_addresses(target):
    assert opener.allowed(target) is True


@pytest.mark.parametrize("target", [
    "http://example.com", "file:///C:/Windows/notepad.exe", "ftp://x/y", "javascript:alert(1)", "https:/x",
    "https://a b", "https://a\tb", "https://a\nb", "https://a\x00b", "https://é.example", "https://a\u00a0b",
    "https://" + "a" * 2041, "-https://x", "--https://x", "https://", "obsidian:/open", "mailto:a@b.c",
    "https://a\x7fb", "https://\u017f.example", " https://x", "https://x ", "", " ", "https",
])
def test_refused_addresses(target):
    assert opener.allowed(target) is False


def test_allowed_folder_and_markdown_files(tmp_path, note):
    assert opener.allowed(tmp_path) is True and opener.allowed(str(tmp_path)) is True
    assert opener.allowed(note) is True and opener.allowed(str(note)) is True
    upper = note.with_name("UP.MD")
    upper.write_text("x", encoding="utf-8")
    assert opener.allowed(upper) is True


def test_refused_files_and_paths(tmp_path, note):
    exe = tmp_path / "run.exe"
    exe.write_text("x", encoding="utf-8")
    bat = tmp_path / "a.md.bat"
    bat.write_text("x", encoding="utf-8")
    txt = tmp_path / "a.txt"
    txt.write_text("x", encoding="utf-8")
    bare = tmp_path / "md"
    bare.write_text("x", encoding="utf-8")
    for target in (exe, bat, txt, bare):
        assert opener.allowed(target) is False
    assert opener.allowed(tmp_path / "missing.md") is False  # does not exist
    assert opener.allowed(tmp_path / "missing") is False
    assert opener.allowed(Path("relative.md")) is False
    assert opener.allowed("youtube/a.md") is False
    assert opener.allowed(str(note) + ".") is False
    assert opener.allowed(str(note) + " ") is False
    assert opener.allowed(str(note) + ":stream") is False
    assert opener.allowed(str(note) + "\x00") is False
    assert opener.allowed("-" + str(note)) is False


def test_refused_network_and_device_paths():
    for target in (r"\\host\share\a.md", "//host/share/a.md", r"\\?\C:\Windows", r"\\.\C:\x.md", r"\\?\UNC\h\s\a.md"):
        assert opener.allowed(target) is False


def test_allowed_never_raises_and_stays_fast_on_odd_input():
    rng = random.Random(7)
    alphabet = string.printable + "éß\u017f\u0000\u202e\ud7ff\U0001f600:/\\.-"
    slowest = 0.0
    for _ in range(3000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 3000)))
        for target in (text, "https://" + text, "obsidian://" + text, "C:\\" + text, "C:/" + text + ".md"):
            started = time.perf_counter()
            result = opener.allowed(target)
            slowest = max(slowest, time.perf_counter() - started)
            assert isinstance(result, bool)
    assert slowest < 0.25


def test_allowed_addresses_match_an_independent_reading():
    """For the address shapes, ``allowed`` agrees with a plain reading of the rule on generated input, and counts
    what it accepted so an always-False ``allowed`` cannot pass."""
    rng = random.Random(11)
    accepted = 0
    for _ in range(4000):
        scheme = rng.choice(["https://", "HTTPS://", "obsidian://", "Obsidian://", "http://", "file://", "ftp://"])
        rest = "".join(rng.choice("abcXYZ019/?&=%#.-_~ \t\n\u00e9") for _ in range(rng.randint(0, 30)))
        target = scheme + rest
        # something after the scheme, all of it printable ASCII with no whitespace
        expected = (scheme.lower() in ("https://", "obsidian://") and bool(rest)
                    and all(0x21 <= ord(c) <= 0x7e for c in rest))
        assert opener.allowed(target) is expected, target
        accepted += expected
    assert accepted > 100  # and some inputs really were accepted, so an always-False allowed cannot pass


# -- open_outside --------------------------------------------------------------------------------


@pytest.fixture
def started(monkeypatch):
    calls = []
    monkeypatch.setattr(proc, "start_outside", lambda cmd: calls.append(cmd))
    return calls


def test_open_outside_starts_the_helper_outside_the_job_and_does_not_wait(started, note):
    proc.open_outside(note)
    assert started == [[sys.executable, "-m", "study_transcriber.opener", "--", str(note)]]


def test_open_outside_passes_an_address_after_the_double_dash(started):
    proc.open_outside("obsidian://open?vault=t&file=a")
    assert started == [[sys.executable, "-m", "study_transcriber.opener", "--", "obsidian://open?vault=t&file=a"]]


def test_open_outside_frozen_uses_the_exe_and_its_flag(started, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    proc.open_outside(tmp_path)
    assert started == [[sys.executable, "--open-outside", "--", str(tmp_path)]]


@pytest.mark.parametrize("target", ["https://a b", "file:///C:/x.md", "relative.md", "-x", "C:\\no\\such.exe", ""])
def test_open_outside_refuses_what_is_not_allowed_before_starting_anything(started, target):
    with pytest.raises(ValueError):
        proc.open_outside(target)
    assert started == []


def test_open_outside_says_os_error_when_the_helper_cannot_start(monkeypatch, tmp_path):
    def broken(cmd):
        raise FileNotFoundError("no python")

    monkeypatch.setattr(proc, "start_outside", broken)
    with pytest.raises(OSError):
        proc.open_outside(tmp_path)


# -- the helper ----------------------------------------------------------------------------------


@pytest.fixture
def shell(monkeypatch):
    """Replaces the one call that would open a real app; records what it was asked to open."""
    opened = []
    monkeypatch.setattr(opener, "_shell_open", lambda target: opened.append(target) or True)
    return opened


def test_main_opens_an_allowed_target_and_returns_zero_silently(shell, note, capsys):
    assert opener.main(["--", str(note)]) == 0
    assert shell == [str(note)]
    assert capsys.readouterr() == ("", "")


def test_main_returns_one_when_the_open_fails(monkeypatch, note, capsys):
    monkeypatch.setattr(opener, "_shell_open", lambda target: False)
    assert opener.main(["--", str(note)]) == 1
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("argv", [[], ["--"], [str(Path.cwd())], ["--", "a", "b"], ["-x", "https://a"],
                                  ["--", "relative.md"], ["--", "https://a b"], ["--", "file:///C:/Windows/notepad.exe"]])
def test_main_refuses_anything_but_double_dash_and_one_allowed_target(shell, argv, capsys):
    assert opener.main(argv) == 1
    assert shell == [] and capsys.readouterr() == ("", "")


class FakeShell:
    """Stands in for ole32 and shell32 (a real call with Windows allowed to speak would open a box in the test run)."""

    class Function:  # a foreign function takes argtypes and restype; a plain method does not
        def __init__(self, call):
            self.call = call

        def __call__(self, *args):
            return self.call(*args)

    def __init__(self, answer: bool):
        self.seen: list[dict] = []
        self.calls: list[str] = []

        def execute(pointer):
            info = pointer._obj
            self.seen.append({"mask": info.fMask, "verb": info.lpVerb, "file": info.lpFile, "show": info.nShow,
                              "size": info.cbSize})
            return answer

        self.CoInitializeEx = self.Function(lambda *args: self.calls.append("init") or 0)
        self.CoUninitialize = self.Function(lambda: self.calls.append("uninit"))
        self.ShellExecuteExW = self.Function(execute)


@pytest.mark.parametrize("answer", [True, False])
def test_shell_open_lets_windows_speak_and_waits_for_the_answer(monkeypatch, answer):
    # SEE_MASK_NOASYNC (0x100) only: no FLAG_NO_UI (0x400), so a file with no app gets Windows' own picker and any
    # other failure its own error box, because nothing else can tell the person (the tool does not wait for the helper).
    fake = FakeShell(answer)
    monkeypatch.setattr(opener.ctypes, "WinDLL", lambda *args, **kwargs: fake)
    assert opener._shell_open(r"C:\notes\x.md") is answer
    (seen,) = fake.seen
    assert seen == {"mask": 0x100, "verb": "open", "file": r"C:\notes\x.md", "show": 1,
                    "size": opener.ctypes.sizeof(opener._ShellExecuteInfo)}
    assert fake.calls == ["init", "uninit"]
    assert not seen["mask"] & 0x400


def test_the_helper_runs_as_a_module_and_refuses_a_bad_target_without_output():
    result = subprocess.run([sys.executable, "-m", "study_transcriber.opener", "--", "file:///C:/Windows/notepad.exe"],
                            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
    assert (result.returncode, result.stdout, result.stderr) == (1, "", "")


def test_the_helper_imports_no_qt_and_no_package_modules():
    code = ("import sys; import study_transcriber.opener as o; "
            "print(sorted(m for m in sys.modules if m.startswith(('PySide6', 'study_transcriber'))))")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                            timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "['study_transcriber', 'study_transcriber.opener']"
