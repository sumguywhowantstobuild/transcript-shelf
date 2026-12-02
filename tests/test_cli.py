"""The ``transcriber`` command (Task 17): ``add`` (a link, or a list in a file), ``run`` and ``check``.

``add`` and ``check`` load no window; ``run`` files with the same worker as the window, here with the fake yt-dlp, engine
helper and FFprobe of ``tests/fakes``, in a temporary working folder (``STUDY_TRANSCRIBER_HOME``-style, passed as ``env``),
so nothing here touches the person's own folder, line, key or window: the pipe, the job object and the start checks are
replaced, and the real pipe is only reached by a helper process that is given a name of its own."""

import builtins
import json
import ntpath
import os
import random
import shutil
import string
import subprocess
import sys
import time
import tomllib
import uuid
from datetime import date
from pathlib import Path
from typing import NamedTuple

import pytest

from study_transcriber import cli, credential
from study_transcriber import setup_steps as steps
from study_transcriber.checker import check_file
from study_transcriber.download import VideoInfo
from study_transcriber.instance import InstanceServer
from study_transcriber.linestore import LineStore
from study_transcriber import lock as tool_lock
from study_transcriber.lock import acquire
from study_transcriber.note import note_rel, render_note
from study_transcriber.paragraphs import Paragraph
from study_transcriber.progress import ProgressBox, row_sub
from study_transcriber.proc import run as real_run
from study_transcriber.repo import MARKER
from study_transcriber.startup import StartupReport, Tools
from study_transcriber.startup import check_tools as real_check_tools
from study_transcriber.window import MainWindow
from test_startup import make_engine
from test_window import waiting_rows, waiting_texts

ROOT = Path(__file__).parent.parent
FAKES = Path(__file__).parent / "fakes"
HELPERS = Path(__file__).parent / "helpers"
RUN_CLI = HELPERS / "run_cli.py"
TODAY = date.today()
A = "https://www.youtube.com/v/one"
B = "https://www.youtube.com/v/two"
FILED = "Filed: A talk (YouTube)"
NOT_A_LINK = "That isn't a link or a video file."
ADDED = "Added as number {}. Its title shows once the download starts."
REAL_HOLD_MUTEX = cli._hold_mutex  # conftest's autouse fixture replaces the module's own with a no-op for every test


class Ran(NamedTuple):
    code: int
    out: list[str]
    err: list[str]


class Git:
    """Every git call the command makes, passed on to the real git (a test that must see none says so)."""

    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        return real_run(cmd, **kwargs)


def git_in(folder, *args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=True)


class Install:
    """A working folder and a transcripts folder (a plain folder, or a git library) that the command can use."""

    def __init__(self, tmp_path: Path, mode: str) -> None:
        self.mode = mode
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.folder = tmp_path / "transcripts"
        self.folder.mkdir()
        (self.folder / MARKER).write_bytes(b"")
        if mode == "library":
            subprocess.run(["git", "init", "-q", "-b", "main", str(self.folder)], check=True, capture_output=True)
            for name, value in (("user.name", "Test"), ("user.email", "test@example.invalid"), ("commit.gpgsign", "false"),
                                ("core.autocrlf", "false"), ("core.hooksPath", str(tmp_path / "no-hooks"))):
                git_in(self.folder, "config", name, value)
            git_in(self.folder, "add", "--", MARKER)
            git_in(self.folder, "commit", "-q", "-m", "first")
        self.engine = tmp_path / "engine"
        self.env = {"STUDY_TRANSCRIBER_HOME": str(self.home), "USERPROFILE": str(tmp_path / "profile"),
                    "LOCALAPPDATA": str(tmp_path / "local")}
        self.write_settings()

    def write_settings(self, extra: str = "") -> None:
        (self.home / "settings.env").write_text(
            f"TRANSCRIPTS_PATH={self.folder}\nKEEP_AS={self.mode}\nENGINE_PATH={self.engine}\n"
            f"YTDLP_PATH={self.home / 'yt-dlp.exe'}\n{extra}", encoding="utf-8")

    def line(self) -> LineStore:
        return LineStore(self.home / "line.db", folder=self.folder)

    def set_up(self) -> None:
        store = self.line()
        store.meta_set(steps.SETUP_DONE_KEY, "1")
        store.close()

    def rows(self):
        store = self.line()
        try:
            return store.snapshot()
        finally:
            store.close()

    def notes(self) -> list[str]:
        return sorted(path.relative_to(self.folder).as_posix() for path in self.folder.glob("*/*.md"))


@pytest.fixture
def install(request, tmp_path):
    made = Install(tmp_path, getattr(request, "param", "folder"))
    made.set_up()
    return made


@pytest.fixture
def told(monkeypatch):
    """The window is not reached (the real pipe is the person's own): each ``refresh`` the command sends is counted. The job
    object is not joined (it would put the test run in one) and the start checks pass (their own tests are in test_startup)."""
    calls: list[int] = []
    monkeypatch.setattr(cli, "_tell_window", lambda: calls.append(1))
    monkeypatch.setattr(cli, "contain_self", lambda: None)
    monkeypatch.setattr(cli, "check_tools", lambda settings, which: StartupReport([], []))
    return calls


@pytest.fixture
def tools(tmp_path):
    return Tools(ytdlp=[sys.executable, str(FAKES / "fake_ytdlp.py")], engine=[sys.executable, str(FAKES / "fake_engine.py")],
                 engine_dir=tmp_path, ffprobe=[sys.executable, str(FAKES / "fake_ffprobe.py")])


@pytest.fixture
def ytdlp_calls(tmp_path, monkeypatch):
    log = tmp_path / "ytdlp.log"
    monkeypatch.setenv("FAKE_YTDLP_LOG", str(log))
    monkeypatch.setenv("FAKE_YTDLP_ID_FROM_URL", "1")  # one fake, a video for each link
    return lambda: [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.fixture
def engine_calls(tmp_path, monkeypatch):
    log = tmp_path / "engine.log"
    monkeypatch.setenv("FAKE_ENGINE_RECORD", str(log))
    return lambda: [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.fixture
def git():
    return Git()


@pytest.fixture
def cmd(install, tools, told, ytdlp_calls, git, capsys):
    """Run the command in this process, with the fakes, and say how it ended."""

    def call(*argv, **kwargs) -> Ran:
        capsys.readouterr()
        code = cli.main(list(argv), env=kwargs.pop("env", install.env), tools=tools, git=kwargs.pop("git", git), **kwargs)
        out, err = capsys.readouterr()
        return Ran(code, out.splitlines(), err.splitlines())

    return call


def write_note(folder: Path, text: str | None = None, video_id="abc123", platform="youtube") -> str:
    info = VideoInfo(platform, video_id, "A talk", "Someone", 60, f"https://www.{platform}.com/watch?v={video_id}", False)
    rel = note_rel(info, date(2026, 11, 20))
    body = text if text is not None else render_note(info, ["ai"], [Paragraph(0.0, "Hello there.")], date(2026, 11, 20),
                                                    info.page_url)
    (folder / platform).mkdir(parents=True, exist_ok=True)
    (folder / rel).write_text(body, encoding="utf-8", newline="")
    return rel


def make_junction(link: Path, target: Path) -> None:
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("a junction could not be made here")


# ---- add -----------------------------------------------------------------------------------------------------------------

def test_add_returns_0_and_window_refreshes(cmd, install, told, ytdlp_calls):
    ran = cmd("add", A, "Python, n8n")
    assert ran == Ran(0, ["Added as number 1, tags: python, n8n. Its title shows once the download starts."], [])
    assert [(row.url, row.topic, row.source) for row in install.rows().waiting] == [(A, "python, n8n", "command")]
    assert told == [1]  # the window, if one is open, is told once
    assert ytdlp_calls() == []  # it returned at once: nothing was downloaded
    assert row_sub(install.rows().waiting[0]) == "YouTube · from a command · python, n8n"


def test_add_says_nothing_to_the_window_when_nothing_was_added(cmd, install, told):
    assert cmd("add", A).code == 0 and told == [1]
    assert cmd("add", A).out == [f"Already waiting as number 1: {A}"] and told == [1]  # the same link again: nothing new
    assert cmd("add", "hello").code == 2 and told == [1]
    assert len(install.rows().waiting) == 1


def test_add_works_while_the_window_holds_the_lock(cmd, install, told):
    held = acquire(install.home)
    assert held is not None
    try:
        ran = cmd("add", A, "ai")
    finally:
        held.release()
    assert ran.code == 0 and [row.url for row in install.rows().waiting] == [A] and told == [1]


def test_add_takes_one_link_with_its_tags_and_a_second_url_refuses_the_line(cmd, install):
    """Review finding 10: positional ``add`` is one link and its tags (a part holding ``://`` refuses the line, as in the
    window); several links are for ``--file`` and ``run``."""
    assert cmd("add", A, "python,", "n8n").code == 0
    assert [(row.url, row.topic) for row in install.rows().waiting] == [(A, "python, n8n")]
    for words in ((B, "ai", "https://example.org/other"), (B, "https://example.org/other"), (B, "ai,", "http://x.example/y")):
        ran = cmd("add", *words)
        assert ran == Ran(2, ["Not added: the topic looks like a link."], []), words
    assert [row.url for row in install.rows().waiting] == [A]  # neither url of a refused line was queued


def test_add_with_an_empty_or_blank_link_is_exit_2_but_a_blank_list_is_exit_0(cmd, install, tmp_path, told):
    """Review finding 16."""
    for words in (("",), ("   ",), ("", "ai")):
        ran = cmd("add", *words)
        assert ran.code == 2 and ran.out == ["That is empty, not a link."] and ran.err == [], words
    listing = tmp_path / "list.txt"
    listing.write_text("\n  \n", encoding="utf-8")
    assert cmd("add", "--file", str(listing)).code == 0
    assert install.rows().waiting == [] and told == []


def test_add_a_link_marked_again_says_so_on_its_row(cmd, install):
    assert cmd("add", A, "again", "python").code == 0
    row = install.rows().waiting[0]
    assert (row.again, row.topic) == (1, "python")
    assert row_sub(row) == "YouTube · from a command · filed again on purpose · python"


def test_add_answers_a_link_under_needs_you_in_the_windows_words(cmd, install):
    store = install.line()
    store.add(A, "")
    store.fail(store.next().id, "download", "x")
    store.close()
    ran = cmd("add", A)
    assert ran == Ran(0, ["Already under Needs you as number 1. Press its Retry to try again."], [])
    assert cmd("add", A, "again").out == [ADDED.format(1)] and len(install.rows().failed) == 0  # again puts it back


def test_add_file_skips_blank_and_reports_bad_lines_exit_2(cmd, install, tmp_path, told):
    listing = tmp_path / "list.txt"
    listing.write_bytes("\n".join([A, "", "not a link", "   ", f"{B} python", "quit", '"C:\\Videos\\talk.mp4"', "-x", ""]
                                  ).encode("utf-8"))
    ran = cmd("add", "--file", str(listing))
    assert ran.code == 2
    assert ran.out == [f"line 1: {ADDED.format(1)}", f"line 3: {NOT_A_LINK}", f"line 5: Added as number 2, tags: python. "
                       "Its title shows once the download starts.", "line 6: That isn't a link. The command takes links only.",
                       "line 7: That isn't a link. The command takes links only.", f"line 8: {NOT_A_LINK}"]
    assert [row.url for row in install.rows().waiting] == [A, B]  # the rest were still added
    assert told == [1]


def test_add_file_reads_utf8_with_a_byte_order_mark_and_windows_line_endings(cmd, install, tmp_path):
    listing = tmp_path / "list.txt"
    listing.write_bytes(b"\xef\xbb\xbf" + f"{A}\r\n{B} ai\r\n".encode())
    ran = cmd("add", f"--file={listing}")
    assert ran.code == 0 and [(row.url, row.topic) for row in install.rows().waiting] == [(A, ""), (B, "ai")]


def test_add_file_with_only_blank_lines_adds_nothing_and_says_so(cmd, install, tmp_path):
    listing = tmp_path / "list.txt"
    listing.write_text("\n  \n\n", encoding="utf-8")
    assert cmd("add", "--file", str(listing)) == Ran(0, ["Nothing to add: the list has no links."], [])


def test_add_file_too_long_refused(cmd, install, tmp_path, told):
    listing = tmp_path / "list.txt"
    listing.write_text("\n".join([A, B, *[""] * 9998]) + "\n", encoding="utf-8")  # 10,000 lines: allowed
    assert cmd("add", "--file", str(listing)).code == 0 and len(install.rows().waiting) == 2
    store = install.line()
    for row in store.snapshot().waiting:
        store.remove(row.id)
    store.close()
    told.clear()
    listing.write_text("\n".join([A, B, *[""] * 9999]) + "\n", encoding="utf-8")  # 10,001 lines: refused, none added
    ran = cmd("add", "--file", str(listing))
    assert ran.code == 2 and ran.out == [] and ran.err == ["The list has more than 10,000 lines, so nothing was added."]
    assert install.rows().waiting == [] and told == []


def test_add_file_with_an_oversized_line_still_answers_the_lines_around_it(cmd, install, tmp_path):
    """Review finding 8: a file over 32 MiB in a few lines is not "more than 10,000 lines", and one oversized invalid entry
    is only its own refusal (it is dropped as it is read, never held whole)."""
    listing = tmp_path / "list.txt"
    with open(listing, "wb") as out:
        out.write((A + " ai\n").encode())
        out.write(b"x" * (33 * 1024 * 1024) + b"\n")  # one line of 33 MiB
        out.write((B + "\n").encode())
    ran = cmd("add", "--file", str(listing))
    assert ran.code == 2 and ran.err == []
    assert ran.out == [f"line 1: Added as number 1, tags: ai. Its title shows once the download starts.",
                       f"line 2: {NOT_A_LINK}", f"line 3: {ADDED.format(2)}"]
    assert [row.url for row in install.rows().waiting] == [A, B]


def test_add_file_stops_counting_at_line_10001_and_queues_nothing(cmd, install, tmp_path, told):
    listing = tmp_path / "list.txt"
    with open(listing, "wb") as out:
        out.write((A + "\n").encode() + b"\n" * 10_000)  # 10,001 lines, then a lot more that is never needed
        out.write(b"y" * (5 * 1024 * 1024))
    ran = cmd("add", "--file", str(listing))
    assert ran.code == 2 and ran.out == [] and ran.err == ["The list has more than 10,000 lines, so nothing was added."]
    assert install.rows().waiting == [] and told == []


def test_add_file_numbers_come_from_the_line_as_it_is_when_a_row_is_taken_between_entries(cmd, install, tmp_path, monkeypatch):
    """Review finding 6: the window's worker takes the first link after the first answer; the next answers count the line
    as it now is, so the number printed is the number the board shows."""
    listing = tmp_path / "list.txt"
    listing.write_text("\n".join([A, B, "https://www.youtube.com/v/three"]) + "\n", encoding="utf-8")
    other = install.line()
    real = cli.add_reply
    calls: list[int] = []

    def watched(*args, **kwargs):
        answer = real(*args, **kwargs)
        if not calls:
            assert other.next().url == A  # the worker of an open window takes the first row
        calls.append(1)
        return answer

    monkeypatch.setattr(cli, "add_reply", watched)
    try:
        ran = cmd("add", "--file", str(listing))
    finally:
        other.close()
    assert ran.code == 0
    assert ran.out == [f"line 1: {ADDED.format(1)}", f"line 2: {ADDED.format(1)}", f"line 3: {ADDED.format(2)}"]
    assert [row.url for row in install.rows().waiting] == [B, "https://www.youtube.com/v/three"]


@pytest.mark.parametrize("data", [b"\xff\xfe\x00bad", "caf\u00e9 https://a.example/\n".encode("latin-1")])
def test_add_file_that_is_not_utf8_text_is_refused_whole(cmd, install, tmp_path, data):
    listing = tmp_path / "list.txt"
    listing.write_bytes(data + b"\n" + A.encode() + b"\n")
    ran = cmd("add", "--file", str(listing))
    assert ran.code == 2 and install.rows().waiting == [] and len(ran.err) == 1 and ran.out == []


def test_add_file_that_is_missing_or_a_folder_is_refused(cmd, install, tmp_path):
    for target in (tmp_path / "nope.txt", tmp_path):
        ran = cmd("add", "--file", str(target))
        assert ran.code == 2 and len(ran.err) == 1 and ran.out == []
    assert install.rows().waiting == []


def test_add_needs_a_link_or_a_list_and_not_both(cmd, install, tmp_path):
    listing = tmp_path / "list.txt"
    listing.write_text(A + "\n", encoding="utf-8")
    for argv in (("add",), ("add", "--file", str(listing), B), ("add", "--file")):
        ran = cmd(*argv)
        assert ran.code == 2 and ran.err and ran.out == []
    assert install.rows().waiting == []


def test_add_is_refused_while_a_library_is_being_made(cmd, install, told):
    steps._write_record(install.home, install.folder, "a-record")
    ran = cmd("add", A)
    assert ran.code == 3 and ran.out == [] and len(ran.err) == 1 and "study library" in ran.err[0]
    assert install.rows().waiting == [] and told == []


def test_add_joins_the_job_before_the_conversion_check_can_start_git(cmd, install, git, told, monkeypatch):
    """Review finding 3: the check of a leftover record can start git, so the process is contained first."""
    steps._write_record(install.home, install.folder, "a-record")

    def refused():
        raise OSError("no job")

    monkeypatch.setattr(cli, "contain_self", refused)
    ran = cmd("add", A)
    assert ran.code == 3 and ran.out == [] and len(ran.err) == 1 and "clean-up" in ran.err[0]
    assert git.calls == [] and install.rows().waiting == [] and told == []
    order = []
    monkeypatch.setattr(cli, "contain_self", lambda: order.append("contain"))
    spy = Git()
    real_conversion = steps.conversion_running
    monkeypatch.setattr(steps, "conversion_running", lambda *a, **k: order.append("conversion") or real_conversion(*a, **k))
    cmd("add", A, git=spy)
    assert order[:2] == ["contain", "conversion"]


def test_add_joins_the_job_once_when_it_has_links_to_add_and_not_when_it_has_none(cmd, install, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "contain_self", lambda: seen.append(1))
    assert cmd("add", A).code == 0 and seen == [1]
    assert cmd("add", "hello").code == 2 and seen == [1]  # nothing to add: nothing is started, nothing is joined


def test_add_first_on_an_unmarked_ready_install_adds_and_sets_the_mark(cmd, install):
    """Review finding 7: ``add`` asks the question ``run`` asks (the start checks) when it has neither a mark nor a history."""
    store = install.line()
    store.meta_set(steps.SETUP_DONE_KEY, "")
    store.close()
    assert cmd("add", A).code == 0 and [row.url for row in install.rows().waiting] == [A]
    store = install.line()
    assert store.meta_get(steps.SETUP_DONE_KEY) == "1"
    store.close()


def test_add_on_a_marked_install_does_not_run_the_start_checks(cmd, install, monkeypatch):
    def never(settings, which):
        raise AssertionError("a marked install is not checked again by add")

    monkeypatch.setattr(cli, "check_tools", never)
    assert cmd("add", A).code == 0


def test_add_on_an_unmarked_install_whose_checks_fail_is_exit_3(cmd, install, monkeypatch):
    store = install.line()
    store.meta_set(steps.SETUP_DONE_KEY, "")
    store.close()
    monkeypatch.setattr(cli, "check_tools", lambda settings, which: StartupReport(["FFmpeg is not installed."], []))
    ran = cmd("add", A)
    assert ran.code == 3 and len(ran.err) == 1 and "First setup" in ran.err[0] and install.rows().waiting == []


def test_add_on_an_unmarked_install_with_filing_history_adds_without_the_checks(cmd, install, monkeypatch):
    store = install.line()
    store.meta_set(steps.SETUP_DONE_KEY, "")
    from study_transcriber.line import FiledNote

    store.add("https://old.example/v", "")
    store.done(store.next().id, FiledNote("youtube/2026-11-20-a-talk-abc123.md", "A talk", "youtube", (), time.time()))
    store.close()
    monkeypatch.setattr(cli, "check_tools", lambda settings, which: (_ for _ in ()).throw(AssertionError("no checks")))
    assert cmd("add", A).code == 0


@pytest.mark.parametrize("path", [r"\\server\share\list.txt", "//server/share/list.txt", r"\\?\UNC\server\share\list.txt",
                                  r"\\.\pipe\list", r"/\server/share/list.txt"])
def test_add_file_on_a_network_path_is_refused_before_the_filesystem_is_touched(cmd, install, monkeypatch, path):
    """Review finding 2: opening a share can make Windows offer the caller's sign-in to that machine. The spy fails at once on
    the forbidden open (it never passes it through), so a broken guard cannot reach a real machine from the test either."""
    forbid_network_open(monkeypatch)
    ran = cmd("add", "--file", path)
    assert ran.code == 2 and ran.out == [] and len(ran.err) == 1 and "network" in ran.err[0]
    assert install.rows().waiting == []


def forbid_network_open(monkeypatch) -> None:
    """``open`` fails at once for anything that names a share, a pipe or the made-up mapped drive; other opens go through."""
    real_open = builtins.open

    def guarded(file, *a, **k):
        name = os.fspath(file) if isinstance(file, (str, bytes, os.PathLike)) else ""
        name = name.decode() if isinstance(name, bytes) else name
        if "server" in name or "pipe" in name or name.upper().startswith("Z:"):
            raise AssertionError(f"the network path was opened: {name}")
        return real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded)


def forbid_marker_probe(monkeypatch) -> None:
    def refused(path):
        raise AssertionError(f"the folder was probed: {path}")

    monkeypatch.setattr(cli, "_is_regular_file", refused)


@pytest.mark.parametrize("path", [r"\\server\share\transcripts", "//server/share/transcripts", r"\\?\UNC\server\share\x"])
def test_check_root_on_a_network_path_is_refused_before_the_filesystem_is_touched(cmd, install, monkeypatch, path):
    forbid_marker_probe(monkeypatch)
    ran = cmd("check", "--root", path, "youtube/2026-11-20-a-talk-abc123.md")
    assert ran.code == 2 and ran.out == [] and len(ran.err) == 1 and "network" in ran.err[0]


def in_a_share(monkeypatch) -> None:
    """The current folder is a share: relative paths are made absolute against it, as Windows itself would."""
    share = r"\\server\share\here"
    monkeypatch.setattr(cli.os.path, "abspath", lambda p: ntpath.normpath(ntpath.join(share, os.fspath(p))))
    monkeypatch.setattr(cli.Path, "cwd", classmethod(lambda cls: cls(share)))


def test_a_relative_list_typed_inside_a_share_is_refused_before_it_is_opened(cmd, install, monkeypatch):
    """Re-check of finding 2: the path as typed looks local; made absolute it is on the share."""
    in_a_share(monkeypatch)
    forbid_network_open(monkeypatch)  # the name holds "server", so even an open of the raw relative name fails at once
    ran = cmd("add", "--file", "server-list.txt")
    assert ran.code == 2 and len(ran.err) == 1 and "network" in ran.err[0]
    assert install.rows().waiting == []


def test_check_inside_a_share_refuses_the_walk_up_and_a_relative_root(cmd, install, monkeypatch):
    in_a_share(monkeypatch)
    forbid_marker_probe(monkeypatch)
    for args in (("check", "youtube/2026-11-20-a-talk-abc123.md"), ("check", "--root", "notes", "youtube/2026-11-20-a.md")):
        ran = cmd(*args)
        assert ran.code == 2 and len(ran.err) == 1 and "network" in ran.err[0]


def _raises(drive):
    raise OSError("the drive table could not be read")


@pytest.mark.parametrize("answer", [lambda d: 4, lambda d: 0, lambda d: 1, _raises],
                         ids=["mapped to a share", "unknown", "no such drive", "the question failed"])
def test_a_drive_that_is_not_known_to_be_local_is_refused(cmd, install, monkeypatch, answer):
    """At Windows' own answer (GetDriveTypeW, faked): only a drive Windows names as local is let through."""
    monkeypatch.setattr(cli, "_drive_type", lambda drive: answer(drive) if drive.upper() == "Z:" else 3)
    forbid_network_open(monkeypatch)
    forbid_marker_probe(monkeypatch)
    ran = cmd("add", "--file", r"Z:\lists\list.txt")
    assert ran.code == 2 and "network" in ran.err[0]
    ran = cmd("check", "--root", r"Z:\transcripts", "youtube/2026-11-20-a.md")
    assert ran.code == 2 and "network" in ran.err[0]
    assert install.rows().waiting == []


@pytest.mark.parametrize("kind", [2, 3, 5, 6])
def test_a_drive_windows_names_as_local_is_let_through(cmd, install, monkeypatch, tmp_path, kind):
    monkeypatch.setattr(cli, "_drive_type", lambda drive: kind)
    listing = tmp_path / "list.txt"
    listing.write_text(A + "\n", encoding="utf-8")
    ran = cmd("add", "--file", str(listing))
    assert ran.code == 0 and not any("network" in line for line in ran.err)


def test_the_local_system_drive_is_not_a_share():
    assert cli._drive_is_remote(os.environ.get("SystemDrive", "C:")) is False


def test_add_without_a_line_means_first_setup_is_not_done(cmd, install, told):
    (install.home / "line.db").unlink()
    for leftover in install.home.glob("line.db*"):
        leftover.unlink()
    ran = cmd("add", A)
    assert ran.code == 3 and ran.out == [] and len(ran.err) == 1 and "First setup" in ran.err[0]
    assert not (install.home / "line.db").exists() and told == []  # looking made nothing


def test_setup_unfinished_exit_3(cmd, install, told, ytdlp_calls, monkeypatch):
    """First setup is not done (the line has no ``setup_done`` mark and nothing was ever filed), and a start check fails."""
    store = install.line()
    store.meta_set(steps.SETUP_DONE_KEY, "")
    store.close()
    monkeypatch.setattr(cli, "check_tools", lambda settings, which: StartupReport(["FFmpeg is not installed."], []))
    for argv in (("add", A), ("run", A)):
        ran = cmd(*argv)
        assert ran.code == 3 and ran.out == [], argv
        assert len(ran.err) == 1 and "First setup" in ran.err[0], ran.err
    assert install.rows().waiting == [] and ytdlp_calls() == [] and told == []
    assert acquire(install.home) is not None  # and the lock was let go


def test_a_working_install_without_the_mark_is_marked_done_as_the_window_does(cmd, install):
    store = install.line()
    store.meta_set(steps.SETUP_DONE_KEY, "")
    store.close()
    ran = cmd("run", A)
    assert ran == Ran(0, [FILED], [])
    store = install.line()
    assert store.meta_get(steps.SETUP_DONE_KEY) == "1"
    store.close()


def test_add_with_a_line_that_cannot_be_read_leaves_it_where_it_is(cmd, install):
    for leftover in install.home.glob("line.db*"):
        leftover.unlink()
    (install.home / "line.db").write_bytes(b"this is not a database" * 100)
    ran = cmd("add", A)
    assert ran.code == 3 and ran.out == [] and len(ran.err) == 1
    assert (install.home / "line.db").read_bytes() == b"this is not a database" * 100  # not moved aside: the window does that
    assert [path.name for path in install.home.glob("line.db*")] == ["line.db"]


# ---- the option-shaped words ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("words", [
    ["-x"], ["--x"], ["--bogus=1"], ["-"], ["--fil=list.txt"], ["--filex"], ["--roo", "x"], ["-1"], ["-f", "list.txt"],
    ["--file-list"], ["---"], ["-h2"], ["--help=me"],
])
def test_link_with_option_shape_refused(cmd, install, words):
    ran = cmd("add", *words)
    assert ran.code == 2, words
    assert ran.out == [NOT_A_LINK] and ran.err == []
    assert install.rows().waiting == []


def test_an_option_shaped_word_before_a_link_refuses_the_one_add_line_and_a_run_goes_on(cmd, install):
    for words in (("-x", A), ("--", "-y", B)):
        ran = cmd("add", *words)  # one line: the words are one entry, refused whole
        assert ran == Ran(2, [NOT_A_LINK], []) and install.rows().waiting == []
    ran = cmd("run", "-x", A)  # a run takes the entries that start like a link as links
    assert ran == Ran(2, [NOT_A_LINK, FILED], [])


@pytest.mark.parametrize("spelling", ["-h", "--help"])
def test_a_help_spelling_in_operand_position_is_an_entry_and_the_run_goes_on(cmd, install, spelling):
    """Review finding 9: help is help only when it is the one word asked; a tag or a link of that spelling is refused as
    input and the later links are still filed."""
    ran = cmd("run", A, spelling, B)
    assert ran == Ran(2, ["Not added: the topic starts with a dash.", FILED], [])
    assert len(install.notes()) == 1 and [row.url for row in install.rows().failed] == []
    ran = cmd("run", spelling, "https://www.youtube.com/v/three")
    assert ran == Ran(2, [NOT_A_LINK, FILED], [])
    assert cmd("add", spelling, A) == Ran(2, [NOT_A_LINK], [])
    assert cmd("add", A, spelling) == Ran(2, ["Not added: the topic starts with a dash."], [])
    assert install.rows().waiting == []
    assert cmd(spelling).code == 0 and cmd("run", spelling).out[0].startswith("usage: transcriber run")  # alone: help


def test_an_option_shaped_tag_refuses_its_link_and_the_dash_is_never_an_option(cmd, install):
    ran = cmd("add", A, "-x")
    assert ran.code == 2 and ran.out == ["Not added: the topic starts with a dash."] and install.rows().waiting == []
    ran = cmd("add", A, "python, -x")  # each part of the tags is checked on its own, as in the window
    assert ran.code == 2 and ran.out == ["Not added: the topic starts with a dash."] and install.rows().waiting == []


def test_a_list_line_that_looks_like_an_option_is_just_not_a_link(cmd, install, tmp_path):
    listing = tmp_path / "list.txt"
    listing.write_text("--file=x\n-h\n--help\n" + A + "\n", encoding="utf-8")
    ran = cmd("add", "--file", str(listing))
    assert ran.code == 2 and ran.out == [f"line 1: {NOT_A_LINK}", f"line 2: {NOT_A_LINK}", f"line 3: {NOT_A_LINK}",
                                         f"line 4: {ADDED.format(1)}"]


def test_run_with_only_option_shaped_words_refuses_them_before_anything_starts(cmd, install, ytdlp_calls, monkeypatch):
    taken = []
    monkeypatch.setattr(cli, "acquire", lambda home: taken.append(home))
    ran = cmd("run", "-x")
    assert ran.code == 2 and ran.out == [NOT_A_LINK] and taken == [] and ytdlp_calls() == []


def test_the_help_flags_still_print_the_usage(cmd, capsys):
    for argv in (["--help"], ["add", "--help"], ["run", "-h"], ["check", "--help"]):
        ran = cmd(*argv)
        assert ran.code == 0 and ran.err == [] and any(line.startswith("usage: transcriber") for line in ran.out), argv


@pytest.mark.parametrize("argv", [[], ["bogus"], ["--bogus"], ["Add", A], ["run"], ["check"], ["check", "a", "b"]])
def test_usage_errors_are_exit_2_on_stderr(cmd, argv):
    ran = cmd(*argv)
    assert ran.code == 2 and ran.out == [] and ran.err


def test_a_usage_error_never_puts_the_callers_control_characters_on_the_error_stream(cmd, install):
    """Review finding 14: argparse's own message echoes the argument; it is cleaned like every other line."""
    ran = cmd("check", "youtube/a.md", "extra\x1b[31m\r\nforged line\x07")
    assert ran.code == 2 and ran.out == []
    assert ran.err and all(line.isprintable() for line in ran.err), [ascii(line) for line in ran.err]
    assert sum("unrecognized arguments" in line for line in ran.err) == 1
    assert [line for line in ran.err if line.startswith("forged")] == []  # the break did not start a line of its own
    ran = cmd("bad\ncommand\x1b[0m")
    assert ran.code == 2 and all(line.isprintable() for line in ran.err) and any("invalid choice" in l for l in ran.err)


def test_fuzz_option_shaped_and_random_words_never_become_options_or_crash(cmd, install, ytdlp_calls):
    rng = random.Random(20261127)
    alphabet = string.printable.replace("\x0b", "").replace("\x0c", "") + "\u00e9\u202e\u0000"
    slowest = 0.0
    for _ in range(300):
        token = "-" + "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        if token in ("-h", "--") or token.startswith(("--help", "-h")) or token.partition("=")[0] in ("--file", "--root"):
            continue
        for command in ("add", "run"):
            started = time.monotonic()
            ran = cmd(command, token)
            slowest = max(slowest, time.monotonic() - started)
            assert ran.code == 2 and ran.err == [] and len(ran.out) == 1, (command, token, ran)
    assert install.rows().waiting == [] and ytdlp_calls() == []
    assert slowest < 2.0, slowest


def test_fuzz_lines_in_a_list_are_each_answered_and_none_breaks_the_rest(cmd, install, tmp_path):
    rng = random.Random(7)
    alphabet = string.printable.replace("\x0b", "").replace("\x0c", "").replace("\r", "").replace("\n", "") + "\u00e9"
    lines = ["".join(rng.choice(alphabet) for _ in range(rng.randint(1, 60))) for _ in range(400)]
    lines = [line for line in lines if line.strip()]
    listing = tmp_path / "list.txt"
    listing.write_text("\n".join(lines + [A]) + "\n", encoding="utf-8")
    started = time.monotonic()
    ran = cmd("add", "--file", str(listing))
    assert time.monotonic() - started < 20
    assert len(ran.out) == len(lines) + 1 and ran.out[-1].endswith(ADDED.format(1)) and ran.code == 2
    assert [row.url for row in install.rows().waiting] == [A]


# ---- the window sees what was added ---------------------------------------------------------------------------------------

def test_an_open_window_draws_the_rows_the_command_added_without_waiting_for_its_timer(qtbot, install, tmp_path):
    store = install.line()
    window = MainWindow(store, ProgressBox(), [], False, lambda target: None, install.home, install.folder, list,
                        poll_ms=3_600_000)  # drawn once; only a refresh can draw the new row
    qtbot.addWidget(window)
    window.show()
    name = f"study-transcriber-test-{uuid.uuid4().hex}"
    server = InstanceServer(name, window.bring_to_front, on_refresh=window.refresh)
    assert server.listen() is True
    helper = None
    try:
        assert waiting_rows(window) == []
        helper = subprocess.Popen([sys.executable, str(RUN_CLI), name, "add", A, "python"], env={**os.environ, **install.env},
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        qtbot.waitUntil(lambda: helper.poll() is not None, timeout=60000)
        out, err = helper.stdout.read(), helper.stderr.read()
        assert helper.returncode == 0, err
        assert out.splitlines() == ["Added as number 1, tags: python. Its title shows once the download starts."]
        assert [waiting_texts(row)[1:] for row in waiting_rows(window)] == [["youtube.com/v/one", "YouTube · from a command · python"]]
        assert window.replyLine.text() != "› Already open: brought to the front."  # drawn, not brought forward
    finally:
        if helper is not None:
            helper.kill()
            helper.wait()
            helper.stdout.close()
            helper.stderr.close()
        server.close()
        store.close()


def test_tell_window_is_quick_and_quiet_when_no_window_is_open(qapp, monkeypatch):
    monkeypatch.setattr(cli, "_window_name", lambda: f"study-transcriber-test-{uuid.uuid4().hex}")
    started = time.monotonic()
    assert cli._tell_window() is None
    assert time.monotonic() - started < 3


def test_the_real_tell_window_swallows_whatever_goes_wrong(qapp, monkeypatch):
    def broken():
        raise RuntimeError("no such pipe")

    monkeypatch.setattr(cli, "_window_name", broken)
    assert cli._tell_window() is None


# ---- run -----------------------------------------------------------------------------------------------------------------

def test_run_files_the_link_with_the_windows_words_and_keeps_the_captions(cmd, install, engine_calls):
    ran = cmd("run", A, "Python, n8n")
    assert ran == Ran(0, [FILED], [])
    (rel,) = install.notes()
    assert check_file(install.folder, rel) == []
    text = (install.folder / rel).read_text(encoding="utf-8")
    assert "python" in text and "n8n" in text and "Hello and welcome." in text
    assert list((install.home / "captions").glob("*.srt"))  # the subtitles are kept for the filing
    assert install.rows().waiting == [] and install.rows().failed == []
    assert len(engine_calls()) == 1


def test_run_uses_the_configured_device(cmd, install, engine_calls):
    assert cmd("run", A).code == 0
    install.write_settings("ENGINE_DEVICE=cpu\n")
    assert cmd("run", B).code == 0
    assert [call["STUDY_TRANSCRIBER_DEVICE"] for call in engine_calls()] == ["gpu", "cpu"]


def test_run_says_already_filed_and_counts_it_as_done(cmd, install):
    assert cmd("run", A).out == [FILED]
    ran = cmd("run", A)
    assert ran == Ran(0, ["Already filed: A talk (YouTube)"], [])
    assert len(install.notes()) == 1


def test_run_exit_1_when_one_fails(cmd, install, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_FAIL_FOR", "/two")
    ran = cmd("run", A, B)
    assert ran.code == 1 and ran.err == []
    assert len(ran.out) == 2 and ran.out[0] == FILED
    assert ran.out[1].startswith("Not filed (download): ") and ran.out[1].endswith(" It's under Needs you.")
    failed = install.rows().failed
    assert [(row.url, row.step) for row in failed] == [(B, "download")]
    assert len(install.notes()) == 1  # the first was filed and the second did not stop it


def test_run_takes_the_links_in_the_order_given_and_prints_each_line_when_it_is_known(cmd, install):
    ran = cmd("run", "hello", A, B)  # a word that is not a link and starts the list is an entry of its own
    assert ran.code == 2 and ran.out == [NOT_A_LINK, FILED, FILED]
    ran = cmd("run", "https://example.org/other", "-x", "https://www.youtube.com/v/three")  # a word after a link is its tags
    assert ran.code == 2 and ran.out == ["Not added: the topic starts with a dash.", FILED]
    assert len(install.notes()) == 3


def test_run_files_only_the_links_it_was_given(cmd, install, ytdlp_calls):
    store = install.line()
    store.add("https://www.youtube.com/v/older", "")  # waiting in the line before the command ran
    store.close()
    ran = cmd("run", B)
    assert ran == Ran(0, [FILED], [])
    assert [row.url for row in install.rows().waiting] == ["https://www.youtube.com/v/older"]  # untouched, still waiting
    assert all("older" not in " ".join(call) for call in ytdlp_calls())


def test_run_files_a_link_that_an_earlier_add_left_waiting_once(cmd, install):
    assert cmd("add", A).code == 0
    ran = cmd("run", A)
    assert ran == Ran(0, [FILED], [])
    assert install.rows().waiting == [] and len(install.notes()) == 1


def test_run_a_link_twice_in_one_call_files_it_once(cmd, install):
    ran = cmd("run", A, A)
    assert ran == Ran(0, [FILED, "Listed twice, so this one was skipped."], [])
    assert len(install.notes()) == 1


def test_run_a_link_twice_whose_filing_fails_does_not_contradict_itself(cmd, install, monkeypatch):
    """Review finding 5: the second one only says it was skipped; it never claims the link was filed."""
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    ran = cmd("run", A, A)
    assert ran.code == 1 and ran.err == [] and len(ran.out) == 2
    assert ran.out[0].startswith("Not filed (download): ") and ran.out[1] == "Listed twice, so this one was skipped."
    assert len(install.rows().failed) == 1


def test_run_a_link_that_is_under_needs_you_is_not_hidden_and_again_files_it(cmd, install, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    assert cmd("run", A).code == 1
    monkeypatch.setenv("FAKE_YTDLP_MODE", "ok")
    ran = cmd("run", A)
    assert ran == Ran(1, ["Already under Needs you. Run it again with the word again after the link to try again."], [])
    assert cmd("run", A, "again").out == [FILED]
    assert install.rows().failed == [] and len(install.notes()) == 1


def test_run_takes_back_a_row_a_stopped_run_left_running_as_the_window_does(cmd, install):
    """Review finding 1: the row the first run had claimed is in progress; the next run puts it back once and files it."""
    store = install.line()
    store.add(A, "python")
    assert store.next() is not None  # claimed, then the process ended
    store.close()
    ran = cmd("run", A)
    assert ran == Ran(0, [FILED], [])
    assert len(install.notes()) == 1 and install.rows().waiting == [] and install.rows().failed == []


def test_run_gives_up_on_a_row_stopped_twice_and_says_so(cmd, install):
    store = install.line()
    store.add(A, "")
    store.next()
    store.recover()  # the first stop: back in the line once
    store.next()  # claimed again, and stopped again
    store.close()
    ran = cmd("run", A)
    assert ran.code == 1 and ran.out == [
        "Already under Needs you. Run it again with the word again after the link to try again."]
    assert ran.err == ["1 link(s) were stopped twice and are now under Needs you."]
    assert install.notes() == [] and [row.url for row in install.rows().failed] == [A]


@pytest.mark.parametrize("install", ["library"], indirect=True)
def test_run_of_a_link_on_the_deleted_list_is_not_filed_and_exits_1(cmd, install):
    """Review finding 4: the refusal is not a filing. An already filed link still exits 0, and ``again`` files it."""
    (install.folder / "deleted.json").write_text(json.dumps([
        {"platform": "youtube", "video_id": "one", "title": "A talk", "deleted_on": "2026-11-03"}]), encoding="utf-8")
    ran = cmd("run", A)
    assert ran.code == 1 and len(ran.out) == 1 and ran.out[0].startswith("You deleted this on ") and ran.err == []
    assert install.notes() == []  # nothing was filed
    ran = cmd("run", A, "again")
    assert ran == Ran(0, [FILED], [])
    assert cmd("run", A).out == ["Already filed: A talk (YouTube)"] and cmd("run", A).code == 0


def test_run_exit_30_returns_1_no_switch(cmd, install, engine_calls, monkeypatch):
    from study_transcriber import engine_setup, switcher

    def never(*args, **kwargs):
        raise AssertionError("the command must not switch the device or set the engine up")

    monkeypatch.setattr(switcher, "DeviceSwitcher", never)
    monkeypatch.setattr(engine_setup, "setup_engine", never)
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit30")
    before = (install.home / "settings.env").read_bytes()
    ran = cmd("run", A)
    (row,) = install.rows().failed
    assert ran == Ran(1, ["Not filed (transcribe): The speech engine could not be used on the graphics card. "
                          f"The audio is kept at: {row.audio} It's under Needs you."], [])
    assert (row.failure, row.attempted_device, row.step) == ("engine", "gpu", "transcribe")
    assert len(engine_calls()) == 1  # no retry, on this device or the other
    assert (install.home / "settings.env").read_bytes() == before  # the device is the person's to change
    install.write_settings("ENGINE_DEVICE=cpu\n")
    again = cmd("run", B)
    assert again.code == 1 and "could not be used on the processor." in again.out[0]
    assert [call["STUDY_TRANSCRIBER_DEVICE"] for call in engine_calls()] == ["gpu", "cpu"]  # each on its configured device only


def test_run_refused_while_window_open_exit_3(cmd, install, told, ytdlp_calls):
    held = acquire(install.home)  # what the open window holds
    assert held is not None
    try:
        ran = cmd("run", A)
    finally:
        held.release()
    assert ran.code == 3 and ran.out == [] and len(ran.err) == 1 and "Transcriber is open" in ran.err[0]
    assert install.rows().waiting == [] and ytdlp_calls() == [] and told == []  # nothing was added or started
    assert cmd("run", A).code == 0  # and it works once the window is closed


def test_run_gives_the_lock_back_however_it_ends(cmd, install, monkeypatch):
    assert cmd("run", A).code == 0
    held = acquire(install.home)
    assert held is not None  # free again after a run
    held.release()
    monkeypatch.setattr(cli, "worker_loop", lambda *args, **kwargs: (_ for _ in ()).throw(KeyboardInterrupt()))
    ran = cmd("run", B)
    assert ran.code == 1 and ran.err == ["Stopped."]
    held = acquire(install.home)
    assert held is not None
    held.release()


def test_run_with_a_start_check_failing_exit_3_and_names_each_problem(cmd, install, told, ytdlp_calls, monkeypatch):
    monkeypatch.setattr(cli, "check_tools", lambda settings, which: StartupReport(
        ["FFmpeg is not installed.", "yt-dlp was not found at somewhere."], ["Deno is not installed"]))
    ran = cmd("run", A)
    assert ran.code == 3 and ran.out == []
    assert ran.err == ["FFmpeg is not installed.", "yt-dlp was not found at somewhere."]
    assert install.rows().waiting == [] and ytdlp_calls() == []
    assert acquire(install.home) is not None


def test_run_with_a_transcripts_folder_that_is_not_one_exit_3(cmd, install):
    (install.folder / MARKER).unlink()
    ran = cmd("run", A)
    assert ran.code == 3 and len(ran.err) == 1 and MARKER in ran.err[0] and install.rows().waiting == []


def test_run_with_settings_that_cannot_be_read_exit_3_naming_the_line(cmd, install):
    (install.home / "settings.env").write_text("NOT_A_NAME=1\n", encoding="utf-8")
    ran = cmd("run", A)
    assert ran.code == 3 and ran.out == [] and ran.err and ran.err[0].startswith("settings.env line 1")


def test_run_is_refused_while_a_library_is_being_made(cmd, install, ytdlp_calls):
    steps._write_record(install.home, install.folder, "a-record")
    ran = cmd("run", A)
    assert ran.code == 3 and "study library" in ran.err[0] and ytdlp_calls() == []


def test_run_joins_the_job_before_anything_else_and_stops_when_it_cannot(cmd, install, told, monkeypatch, ytdlp_calls):
    order = []
    monkeypatch.setattr(cli, "contain_self", lambda: order.append("contain"))
    real_acquire = cli.acquire
    monkeypatch.setattr(cli, "acquire", lambda home: order.append("lock") or real_acquire(home))
    assert cmd("run", A).code == 0 and order == ["contain", "lock"]

    def refused():
        raise OSError("no job")

    monkeypatch.setattr(cli, "contain_self", refused)
    ran = cmd("run", B)
    assert ran.code == 3 and ran.out == [] and len(ran.err) == 1 and "clean-up" in ran.err[0]
    assert install.rows().waiting == [] and "/two" not in " ".join(" ".join(call) for call in ytdlp_calls())


def test_run_updates_ytdlp_once_like_the_window_does(cmd, install, ytdlp_calls):
    assert cmd("run", A, B).code == 0
    assert sum(1 for call in ytdlp_calls() if "-U" in call) == 1


def test_run_keeps_standard_output_to_one_answer_for_each_entry_and_sends_notices_to_error(cmd, install, monkeypatch):
    """Review finding 12: a worker notice (a backup's, say) between outcomes is never an answer for a link."""
    from study_transcriber import worker

    real = worker.process
    seen: list[str] = []

    def with_a_notice(item, ctx):
        seen.append(item.url)
        ctx.say(f"Backup: a notice while {item.url.rsplit('/', 1)[-1]} runs")
        return real(item, ctx)

    monkeypatch.setattr(worker, "process", with_a_notice)
    ran = cmd("run", A, B)
    assert ran.code == 0 and ran.out == [FILED, FILED]
    assert ran.err == ["Backup: a notice while one runs", "Backup: a notice while two runs"]
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    ran = cmd("run", "https://www.youtube.com/v/three")
    assert ran.code == 1 and len(ran.out) == 1 and ran.out[0].startswith("Not filed (download)")
    assert ran.err == ["Backup: a notice while three runs"]


def test_run_tries_each_requested_row_once_in_order(cmd, install, monkeypatch):
    """Review finding 15: a batch of n links is n claims, not n squared over two."""
    attempts: list = []
    real = LineStore.next
    monkeypatch.setattr(LineStore, "next", lambda self, only=None: attempts.append(only) or real(self, only=only))
    ran = cmd("run", A, B, "https://www.youtube.com/v/three")
    assert ran.code == 0 and len(ran.out) == 3
    assert len(attempts) == 3 and None not in attempts and attempts == sorted(set(attempts))


def test_run_marks_the_lock_as_a_commands_while_it_works_and_clears_it_after(cmd, install, monkeypatch):
    """Review finding 11: a window launched meanwhile is told a command is filing, not that Transcriber is unresponsive."""
    inside: list[bool] = []
    real = cli.worker_loop

    def watching(ctx, finished, **kwargs):
        inside.append(tool_lock.command_holds(install.home))
        return real(ctx, finished, **kwargs)

    monkeypatch.setattr(cli, "worker_loop", watching)
    assert tool_lock.command_holds(install.home) is False
    assert cmd("run", A).code == 0
    assert inside == [True] and tool_lock.command_holds(install.home) is False
    assert not list(install.home.glob("*.tmp"))  # written whole, no temporary left behind
    monkeypatch.setattr(cli, "worker_loop", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert cmd("run", B).code == 1 and tool_lock.command_holds(install.home) is False
    held = acquire(install.home)
    assert held is not None
    held.release()


def named_mutex_exists(name: str) -> bool:
    """Whether a mutex of that name exists, looked up without making it (the way Inno's ``AppMutex`` looks)."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.OpenMutexW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel32.OpenMutexW(0x00100000, False, name)  # SYNCHRONIZE
    if handle:
        kernel32.CloseHandle(handle)
    return bool(handle)


def test_run_holds_the_apps_mutex_while_it_works_so_the_installer_refuses_an_upgrade_underneath_it(cmd, install, monkeypatch):
    """End-of-plan review, F2: Inno's ``AppMutex`` saw only the window. A running ``transcriber run`` holds the same mutex
    for as long as it works (a made-up name stands in for the real one, so a test run never stops an install here), and lets
    it go when it ends, however it ends."""
    from study_transcriber import mutex

    name = f"study-transcriber-test-{uuid.uuid4().hex}"
    monkeypatch.setattr(mutex, "APP_MUTEX", name)
    monkeypatch.setattr(cli, "_hold_mutex", REAL_HOLD_MUTEX)
    seen: list[bool] = []
    real = cli.worker_loop

    def watching(ctx, finished, **kwargs):
        seen.append(named_mutex_exists(name))
        return real(ctx, finished, **kwargs)

    monkeypatch.setattr(cli, "worker_loop", watching)
    assert not named_mutex_exists(name)
    assert cmd("run", A).code == 0
    assert seen == [True] and not named_mutex_exists(name)
    monkeypatch.setattr(cli, "worker_loop", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    assert cmd("run", B).code == 1 and not named_mutex_exists(name)  # an ended run lets go of it too


def test_run_refused_for_a_window_never_holds_the_mutex(cmd, install, monkeypatch):
    from study_transcriber import mutex

    name = f"study-transcriber-test-{uuid.uuid4().hex}"
    monkeypatch.setattr(mutex, "APP_MUTEX", name)
    monkeypatch.setattr(cli, "_hold_mutex", lambda: pytest.fail("the mutex was taken for a run that was refused"))
    held = acquire(install.home)  # a window
    try:
        assert cmd("run", A).code == 3
    finally:
        held.release()
    assert not named_mutex_exists(name)


def test_the_commands_mutex_is_the_one_the_window_holds_and_the_installer_looks_for(monkeypatch):
    """One name, not two: the command's hold reads the same constant the window and the build do (``mutex.APP_MUTEX``)."""
    from study_transcriber import app, mutex

    assert app.APP_MUTEX == mutex.APP_MUTEX and app.create_mutex is mutex.create_mutex
    made: list[str] = []
    monkeypatch.setattr(mutex, "create_mutex", lambda name: made.append(name) or 99)
    assert REAL_HOLD_MUTEX() == 99 and made == [mutex.APP_MUTEX]


def test_the_windows_own_hold_and_the_commands_do_not_block_each_other(monkeypatch):
    """Creating a mutex that exists opens it (Windows answers "already exists", and still gives a handle), so a window that
    starts while a command holds the name, or a command that does after the window, still gets its own handle."""
    from study_transcriber import mutex

    name = f"study-transcriber-test-{uuid.uuid4().hex}"
    first, second = mutex.create_mutex(name), mutex.create_mutex(name)
    try:
        assert first and second
    finally:
        mutex.close_mutex(second)
        assert named_mutex_exists(name)  # the first holder still keeps it
        mutex.close_mutex(first)
    assert not named_mutex_exists(name)
    mutex.close_mutex(None)  # nothing to let go of: no error


def test_run_refused_for_a_window_leaves_no_mark_and_does_not_touch_a_windows_lock(cmd, install):
    held = acquire(install.home)  # a window
    try:
        assert cmd("run", A).code == 3
        assert tool_lock.command_holds(install.home) is False
    finally:
        held.release()


def test_run_with_a_working_folder_that_cannot_be_used_is_a_start_problem_not_a_failed_link(cmd, install, tmp_path):
    """Review finding 13."""
    occupied = tmp_path / "a-file-where-the-folder-should-be"
    occupied.write_text("not a folder", encoding="utf-8")
    ran = cmd("run", A, env={**install.env, "STUDY_TRANSCRIBER_HOME": str(occupied)})
    assert ran.code == 3 and ran.out == [] and len(ran.err) == 1 and "working folder" in ran.err[0]
    assert occupied.read_text(encoding="utf-8") == "not a folder"


def test_run_never_prints_a_control_character_from_a_title(cmd, install, monkeypatch):
    title = "Evil \x1b[2J\x07 talk \u202e\u2028end"
    monkeypatch.setenv("FAKE_YTDLP_JSON", json.dumps({
        "id": "abc123", "extractor_key": "Youtube", "title": title, "uploader": "A speaker", "duration": 84.4,
        "webpage_url": "https://www.youtube.com/watch?v=abc123", "is_live": False}))
    ran = cmd("run", A)
    assert ran.code == 0 and len(ran.out) == 1 and ran.out[0].startswith("Filed: ")
    assert all(ch.isprintable() for ch in ran.out[0]), ascii(ran.out[0])


@pytest.mark.parametrize("install", ["library"], indirect=True)
def test_run_in_a_library_commits_the_note_like_the_window(cmd, install, git):
    ran = cmd("run", A)
    assert ran == Ran(0, [FILED], [])
    (rel,) = install.notes()
    assert git_in(install.folder, "ls-files", "--", rel).stdout.split() == [rel]
    assert len(git_in(install.folder, "log", "--format=%s").stdout.splitlines()) == 2  # the first commit and the notes' own
    assert git_in(install.folder, "status", "--porcelain").stdout.strip() == ""
    assert git.calls  # a library does use git


def test_run_in_a_folder_makes_no_git_call_at_all(cmd, install, git, monkeypatch):
    assert cmd("run", A).code == 0 and cmd("run", B).code == 0
    assert git.calls == [] and not (install.folder / ".git").exists()


# ---- git absent ------------------------------------------------------------------------------------------------------------

def test_add_run_check_with_git_absent(cmd, install, git, tmp_path, monkeypatch):
    """The three commands in a plain folder, with no git on the path: none starts git, and each works."""
    empty = tmp_path / "no-programs"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert shutil.which("git") is None
    assert cmd("add", A).code == 0
    ran = cmd("run", B)
    assert ran == Ran(0, [FILED], [])
    (rel,) = install.notes()
    monkeypatch.chdir(install.folder)
    assert cmd("check", rel).code == 0
    assert git.calls == []


def test_the_real_start_checks_need_no_git_in_a_plain_folder(cmd, install, git, tmp_path, monkeypatch):
    """Review finding 17: the start checks themselves run (only the saved search path, which could bring the person's own git
    back, is not read), with the non-git programs found and a whole fake engine, and git is not on the path."""
    empty = tmp_path / "no-programs"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert shutil.which("git") is None
    (install.home / "yt-dlp.exe").write_bytes(b"")
    make_engine(install.engine)
    monkeypatch.setattr(cli, "check_tools", lambda settings, which: real_check_tools(settings, which, refresh=lambda: []))
    found = {"ffmpeg": r"C:\fake\ffmpeg.exe", "ffprobe": r"C:\fake\ffprobe.exe", "deno": r"C:\fake\deno.exe"}
    which = lambda name: found.get(name)  # noqa: E731
    assert cmd("add", A, which=which).code == 0
    ran = cmd("run", B, which=which)
    assert ran == Ran(0, [FILED], [])
    (rel,) = install.notes()
    monkeypatch.chdir(install.folder)
    assert cmd("check", rel).code == 0
    assert git.calls == []
    found.pop("ffprobe")  # and the real check is really in the path of the command: a missing program stops it
    ran = cmd("run", "https://www.youtube.com/v/three", which=which)
    assert ran.code == 3 and ran.err == ["FFprobe is not installed."]


@pytest.mark.parametrize("install", ["library"], indirect=True)
def test_a_library_without_git_still_takes_links_but_run_says_git_is_missing(cmd, install, tmp_path, monkeypatch, ytdlp_calls):
    empty = tmp_path / "no-programs"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert shutil.which("git") is None
    assert cmd("add", A).code == 0  # adding needs no git
    ran = cmd("run", A)
    assert ran.code == 3 and ran.out == [] and len(ran.err) == 1 and "git could not be run" in ran.err[0]
    assert ytdlp_calls() == [] and len(install.rows().waiting) == 1  # still waiting for the window or a later run


# ---- check -----------------------------------------------------------------------------------------------------------------

def test_check_passes_and_fails_with_problems(cmd, install, monkeypatch):
    rel = write_note(install.folder)
    monkeypatch.chdir(install.folder)
    assert cmd("check", rel) == Ran(0, [f"{rel}: passes the check."], [])
    (install.folder / rel).write_text("just some words, no front matter\n", encoding="utf-8", newline="")
    problems = check_file(install.folder, rel)
    assert problems  # the comparison below is not two empty lists
    ran = cmd("check", rel)
    assert ran == Ran(1, [f"{rel}: {problem}" for problem in problems], [])
    (install.folder / rel).unlink()
    assert cmd("check", rel) == Ran(1, [f"{rel}: the note was not found"], [])


def test_check_root_by_marker_in_folder_mode(cmd, install, tmp_path, monkeypatch, git):
    rel = write_note(install.folder)
    assert not (install.folder / ".git").exists()  # a plain folder: found by its marker, not by git
    deep = install.folder / "youtube" / "sub" / "deeper"
    deep.mkdir(parents=True)
    for start in (install.folder, install.folder / "youtube", deep):
        monkeypatch.chdir(start)
        assert cmd("check", rel).code == 0, start  # walked up to the marker
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert cmd("check", "--root", str(install.folder), rel).code == 0
    assert cmd("check", rel, "--root", str(install.folder)).code == 0
    assert cmd("check", f"--root={install.folder}", rel).code == 0
    monkeypatch.chdir(tmp_path)
    assert cmd("check", "--root", "transcripts", rel).code == 0  # a relative root is the current folder's
    assert git.calls == []


def test_check_finds_the_nearest_marker_and_never_a_marker_that_is_not_a_file(cmd, install, tmp_path, monkeypatch):
    rel = write_note(install.folder)
    inner = install.folder / "inner"
    inner.mkdir()
    (inner / MARKER).write_bytes(b"")
    monkeypatch.chdir(inner)
    assert cmd("check", rel) == Ran(1, [f"{rel}: the note was not found"], [])  # the inner folder is the root, not the outer
    (inner / MARKER).unlink()
    (inner / MARKER).mkdir()  # a folder called the marker's name is not a marker
    assert cmd("check", rel).code == 0  # so the search goes on to the outer folder


def test_check_without_a_root_exit_3(cmd, install, tmp_path, monkeypatch):
    rel = write_note(install.folder)
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    monkeypatch.chdir(nowhere)
    ran = cmd("check", rel)
    assert ran.code == 3 and ran.out == [] and len(ran.err) == 1 and "--root" in ran.err[0]
    (nowhere / "plain").mkdir()
    ran = cmd("check", "--root", str(nowhere / "plain"), rel)  # a root with no marker is not a transcripts folder
    assert ran.code == 3 and len(ran.err) == 1
    ran = cmd("check", "--root", str(nowhere / "missing"), rel)
    assert ran.code == 3 and len(ran.err) == 1


@pytest.mark.parametrize("rel", [
    "../outside.md", "youtube/../../outside.md", "youtube/..\\..\\outside.md", "C:\\outside.md", "/outside.md",
    "youtube\\2026-11-20-a-talk-abc123.md", "elsewhere/2026-11-20-a-talk-abc123.md", "youtube/2026-11-20-a-talk-abc123.txt",
    "youtube/", "youtube", "", "youtube/sub/2026-11-20-a-talk-abc123.md", "youtube/..", "youtube/c:evil.md",
    "youtube/2026-11-20-a-talk-abc123.md:stream", "youtube/a?b.md", "youtube/a*b.md", "youtube/CON .md\x00",
])
def test_check_refuses_rel_outside_root(cmd, install, tmp_path, monkeypatch, rel):
    (tmp_path / "outside.md").write_text("---\n---\n", encoding="utf-8")
    monkeypatch.chdir(install.folder)

    def read(*args, **kwargs):
        raise AssertionError("a path that is not a note path is never read")

    monkeypatch.setattr(cli, "check_file", read)
    ran = cmd("check", rel)
    assert ran.code == 2 and ran.out == [] and len(ran.err) == 1, (rel, ran)


def test_check_refuses_a_note_behind_a_junction_or_that_is_one(cmd, install, tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    rel = write_note(outside)
    make_junction(install.folder / "youtube", outside / "youtube")  # the platform folder leads out of the root
    monkeypatch.chdir(install.folder)

    def read(*args, **kwargs):
        raise AssertionError("never read")

    monkeypatch.setattr(cli, "check_file", read)
    ran = cmd("check", rel)
    assert ran.code == 2 and ran.out == [] and len(ran.err) == 1


def test_check_reads_the_note_only_through_the_checker(cmd, install, monkeypatch):
    rel = write_note(install.folder)
    seen = []
    monkeypatch.setattr(cli, "check_file", lambda root, name: seen.append((root, name)) or ["a problem"])
    monkeypatch.chdir(install.folder)
    assert cmd("check", rel) == Ran(1, [f"{rel}: a problem"], [])
    assert len(seen) == 1 and seen[0][1] == rel and Path(seen[0][0]).resolve() == install.folder.resolve()


# ---- loading, the entry points and the words ---------------------------------------------------------------------------------

def run_helper(install, *argv):
    result = subprocess.run([sys.executable, str(RUN_CLI), f"study-transcriber-test-{uuid.uuid4().hex}", *argv],
                            env={**os.environ, **install.env}, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                            timeout=120)
    lines = result.stderr.splitlines()
    assert lines and lines[-1].startswith("LOADED "), result.stderr
    return result, [word == "True" for word in lines[-1].split()[1:]]


def test_add_and_check_load_no_widgets_and_no_window(install):
    rel = write_note(install.folder)
    for argv in (("check", "--root", str(install.folder), rel), ("add", A, "ai"), ("add", "hello")):
        result, loaded = run_helper(install, *argv)
        assert result.returncode in (0, 2), (argv, result.stderr)
        assert loaded == [False, False, False], (argv, loaded)  # no Qt widgets, no window, no app module
    assert [row.url for row in install.rows().waiting] == [A]


def test_the_module_entry_point_runs_the_command_and_the_console_script_names_main():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["scripts"] == {"transcriber": "study_transcriber.cli:main"}
    assert cli.main.__module__ == "study_transcriber.cli"


def test_python_dash_m_check_runs_in_a_console_with_another_code_page(install):
    rel = write_note(install.folder)
    result = subprocess.run([sys.executable, "-m", "study_transcriber", "check", "--root", str(install.folder), rel],
                            env={**os.environ, **install.env, "PYTHONIOENCODING": "cp1252"}, capture_output=True,
                            stdin=subprocess.DEVNULL, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.decode("utf-8").splitlines() == [f"{rel}: passes the check."]


def test_the_streams_are_made_utf_8_whatever_the_console_uses(monkeypatch):
    import io

    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", newline="\n")
    err = io.TextIOWrapper(io.BytesIO(), encoding="cp437", errors="strict", newline="\n")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    cli._use_utf8()
    print("caf\u00e9 \u2192 \u65e5\u672c", file=out, flush=True)
    print("\u2192 \ud800", file=err, flush=True)  # even a lone surrogate is written (replaced), never an error
    assert out.buffer.getvalue().decode("utf-8") == "caf\u00e9 \u2192 \u65e5\u672c\n"
    assert err.buffer.getvalue().decode("utf-8").startswith("\u2192 ")


def test_plain_text_leaves_no_control_or_direction_characters():
    messy = "A \x1b[31mred\x1b[0m title\x07\r\nwith \u202eflipped\u202c words\u2028and\u00a0spaces\x00\x7f\x85"
    clean = cli._plain(messy)
    assert clean == "A [31mred [0m title with flipped words and spaces"  # each one turned into a space, then spaces squeezed
    assert clean.isprintable() and "\n" not in clean and "  " not in clean
    assert cli._plain("Filed: A talk (YouTube)") == "Filed: A talk (YouTube)"  # ordinary words are not changed
    assert cli._plain("caf\u00e9 \u65e5\u672c") == "caf\u00e9 \u65e5\u672c"


# ---- the key and unexpected errors -------------------------------------------------------------------------------------------

def test_the_laptop_key_and_raw_messages_are_never_printed(cmd, install, canary, monkeypatch, tmp_path):
    credential.save(canary)
    rel = write_note(install.folder)
    monkeypatch.chdir(install.folder)
    seen: list[str] = []
    for argv in (("add", A), ("add", "nope"), ("run", B), ("check", rel), ("check", "../x.md"), ("run", "-x")):
        ran = cmd(*argv)
        seen += ran.out + ran.err
    assert seen and not any(canary in line for line in seen)

    class Broken(Exception):
        pass

    def explode(*args, **kwargs):
        raise Broken(f"raw outside text {canary}")

    monkeypatch.setattr(cli, "LineStore", explode)
    ran = cmd("add", A)
    assert ran.code == 3 and ran.out == [] and ran.err == ["Something unexpected went wrong (Broken)."]


def test_an_unexpected_error_in_run_or_check_is_one_plain_line_and_exit_1(cmd, install, monkeypatch):
    def explode(*args, **kwargs):
        raise RuntimeError("raw words from somewhere")

    monkeypatch.setattr(cli, "worker_loop", explode)
    ran = cmd("run", A)
    assert ran.code == 1 and ran.err == ["Something unexpected went wrong (RuntimeError)."] and ran.out == []
    monkeypatch.setattr(cli, "check_file", explode)
    rel = write_note(install.folder)
    monkeypatch.chdir(install.folder)
    ran = cmd("check", rel)
    assert ran.code == 1 and ran.err == ["Something unexpected went wrong (RuntimeError)."]


def test_the_exit_codes_and_the_limit_are_the_plans():
    assert (cli.EXIT_OK, cli.EXIT_FAILED, cli.EXIT_BAD_INPUT, cli.EXIT_CANT_START) == (0, 1, 2, 3)
    assert cli.MAX_LINES == 10_000
