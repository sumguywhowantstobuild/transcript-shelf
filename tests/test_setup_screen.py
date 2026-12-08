"""First setup's screens (Task 16, half 2): the setup screen, its place in the window, and Settings' Open first setup and
Make it a study library. Offscreen Qt. The logic half (``setup_steps``) is never imported here: the screen takes it as its
``steps`` argument and these tests pass ``FakeSteps`` below, which has exactly the names of the frozen connection. The line
is the in-memory one, the Credential Manager the per-test one, GitHub a fake, and no test reaches the network.

Every state is also drawn in both themes and the narrow layout; with ``T16_SHOTS_DIR`` set the pictures are saved there."""

import dataclasses
import html
import inspect
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from fake_github import FakeGitHub, response
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QWidget
from test_theme import contrast

from transcript_shelf import credential, engine_setup, motion, setup_screen, setup_steps, theme, ui
from transcript_shelf.background import Background
from transcript_shelf.engine_setup import SetupResult, SetupStep
from transcript_shelf.gate import WorkerGate
from transcript_shelf.line import FiledNote, MemoryLine, folder_key
from transcript_shelf.notices import Recheck
from transcript_shelf.progress import ProgressBox
from transcript_shelf.proc import Result
from transcript_shelf.repo import MARKER
from transcript_shelf.settings import file_stamp, load_settings, write_values
from transcript_shelf.settings_screen import SettingsScreen
from transcript_shelf.window import MainWindow

LINK = "https://vm.tiktok.com/ZMmadeup1/"
HOSTILE = r'<b>x</b><img src="\\host\share\p.png">'  # markup and a network path, written raw: two backslashes
BACKUP = "https://github.com/someone/made-up-transcripts.git"
BACKUP_PATH = "/repos/someone/made-up-transcripts"
INTRO = ("You need Windows 10 or 11 and about 2 GB free for the speech engine. A GitHub account is needed only for the "
         "backup and the phone; pasting links works without one.")
PROCESSOR_NOTE = ("Transcribing on the processor is slower: a 10-minute video takes about 1 to 4 minutes on a recent "
                  "laptop.")
OTHER_SOFTWARE = ("If this folder is inside OneDrive or another git repository, that software may copy your notes too.")
LIBRARY_SAVED = {"KEEP_AS": "library", "TRANSCRIPTS_REMOTE": ""}  # what a conversion tells the running worker, in one call
NAMES = {"programs": "Programs", "engine": "Speech engine", "folder": "Transcripts folder"}


# ---- the logic half's names, as the frozen connection gives them (a stand-in; half 1 owns the real one) -----------------

@dataclass(frozen=True)
class StepResult:
    ok: bool
    message: str
    offer_processor: bool = False
    needs_identity: bool = False
    kept: tuple = ()


@dataclass(frozen=True)
class ProgramRow:
    name: str
    found: bool
    required: bool
    why: str
    winget: str | None


@dataclass(frozen=True)
class LibraryPreview:
    notes: tuple
    scaffold: tuple
    readme: str
    untracked: tuple
    resume: bool


class FakeEngineRun:
    """``EngineRun``: fields read under a lock; every read records the thread it was made on."""

    def __init__(self, device: str) -> None:
        self.device = device
        self._lock = threading.Lock()
        self._done = False
        self._result = None
        self._step = None
        self._text = "starting"
        self.read_on: set[int] = set()

    @property
    def done(self) -> bool:
        self.read_on.add(threading.get_ident())
        with self._lock:
            return self._done

    @property
    def result(self):
        self.read_on.add(threading.get_ident())
        with self._lock:
            return self._result

    @property
    def step(self):
        self.read_on.add(threading.get_ident())
        with self._lock:
            return self._step

    def text(self) -> str:
        self.read_on.add(threading.get_ident())
        with self._lock:
            return self._text

    def push(self, step, text: str) -> None:
        with self._lock:
            self._step, self._text = step, text

    def finish(self, result) -> None:
        with self._lock:
            self._result, self._done = result, True


def default_rows(found: bool = True, ytdlp: bool = True, git: bool = True, deno: bool = False, keep_as: str = "library"):
    return [ProgramRow("FFmpeg and FFprobe", found, True, "Read the sound out of each video.", "Gyan.FFmpeg"),
            ProgramRow("yt-dlp", ytdlp, True, "Downloads the video from its site.", None),
            ProgramRow("Git", git, keep_as == "library", "Keeps the history of your notes, and the backup.", "Git.Git"),
            ProgramRow("Deno", deno, False, "Lets the downloader open YouTube videos. Other sites work without it.",
                       "DenoLand.Deno")]


class FakeSteps:
    SETUP_DONE_KEY = "setup_done"
    MARKS_KEY = "setup_marks"
    TEST_ITEM_KEY = "setup_test_item"
    REQUIRED_STEPS = ("programs", "engine", "folder")  # Try one link is recommended, never needed (Task 16b)
    STEPS = ("programs", "engine", "folder", "phone", "shortcut", "test")
    PROCESSOR_NOTE = PROCESSOR_NOTE
    OTHER_SOFTWARE = OTHER_SOFTWARE

    def __init__(self, home: Path) -> None:
        self.home = home
        self.calls: list[tuple] = []
        self.rows_found = True
        self.ytdlp_found = True
        self.git_found = True
        self.driver = "gpu"
        self.card: str | None = "NVIDIA Made-up Card"
        self.engines: list[FakeEngineRun] = []
        self.folder_result = StepResult(True, "Folder ready.")
        self.folder_results: list[StepResult] = []
        self.backup_answer = "private"
        self.push_result = StepResult(True, "Backup works: a test push to GitHub went through.")
        self.shortcut_result = StepResult(True, "Added to the Start menu and to the desktop.")
        self.installed = False
        self.preview = LibraryPreview(("tiktok/a.md", "tiktok/b.md", "youtube/c.md"), ("CLAUDE.md", "how-to.md"),
                                      "replace", ("notes.txt", "draft.md"), False)
        self.library_result = StepResult(True, "Your notes are now a study library.")
        self.ytdlp_result = StepResult(True, "yt-dlp is installed.")
        self.threads: dict[str, int] = {}
        self.save_problem: str | None = None
        self.block_library: threading.Event | None = None
        self.identity_wanted = False
        self.made = threading.Event()  # make_library got to its end
        self.note_count = 3
        self.pushed_settings: list = []
        self.hold_rows: threading.Event | None = None  # a held programs check (the first thing every check asks)
        self.hold_ytdlp: threading.Event | None = None  # a held yt-dlp download (the folder job queues behind it)
        self.rows_error = False

    # marks, steps, finishing
    def marks(self, line):
        return {m for m in (line.meta_get(self.MARKS_KEY) or "").split(",") if m}

    def add_mark(self, line, mark):
        if mark not in ("mode", "shortcut", "test", "phone-later"):
            raise ValueError(mark)
        line.meta_set(self.MARKS_KEY, ",".join(sorted(self.marks(line) | {mark})))

    def can_finish(self, done):
        left = [NAMES[name] for name in self.REQUIRED_STEPS if not done.get(name)]
        return (not left, left)

    def finish(self, line):
        self.calls.append(("finish",))
        line.meta_set(self.SETUP_DONE_KEY, "1")

    def save_values(self, home, changes):
        self.calls.append(("save_values", dict(changes)))
        if self.save_problem is not None:
            return self.save_problem
        write_values(home, changes, file_stamp(home))
        return None

    # programs
    def program_rows(self, settings, keep_as, which=None):
        self.calls.append(("program_rows", keep_as))
        if self.hold_rows is not None:
            self.hold_rows.wait(10)
        if self.rows_error:
            raise OSError("a check that broke")
        return default_rows(self.rows_found, self.ytdlp_found, self.git_found, keep_as=keep_as)

    def programs_done(self, rows):
        return all(row.found for row in rows if row.required)

    def fetch_ytdlp(self, home, target, fetch=None, on_bytes=None):
        self.calls.append(("fetch_ytdlp", target))
        self.threads["fetch_ytdlp"] = threading.get_ident()
        if self.hold_ytdlp is not None:
            self.hold_ytdlp.wait(10)
        if self.ytdlp_result.ok:
            self.ytdlp_found = True
        return self.ytdlp_result

    # engine
    def suggested_device(self):
        return self.driver

    def graphics_card_name(self, run=None):
        self.threads["card"] = threading.get_ident()
        return self.card

    def start_engine(self, home, settings, device, gate, *, setup=None, clip=None):
        self.calls.append(("start_engine", device))
        run = FakeEngineRun(device)
        self.engines.append(run)
        return run

    # folder
    def suggested_folder(self):
        return self.home / "Documents" / "Transcripts"

    def prepare_folder(self, home, settings, folder, mode, *, identity=None, git=None):
        self.calls.append(("prepare_folder", folder, mode, identity))
        self.threads["prepare_folder"] = threading.get_ident()
        if self.folder_results:
            return self.folder_results.pop(0)
        return self.folder_result

    def check_backup(self, address, folder, github=None, git=None):
        self.calls.append(("check_backup", address, folder))
        self.threads["check_backup"] = threading.get_ident()
        return self.backup_answer

    def library_note_count(self, folder, git=None):
        self.calls.append(("library_note_count", folder))
        self.threads["library_note_count"] = threading.get_ident()
        return self.note_count

    def test_push(self, home, settings, address, *, folder, git=None, github=None):
        self.calls.append(("test_push", address, folder))
        self.push_github = github  # the client the step's own privacy check is given
        self.pushed_settings.append(settings)
        self.threads["test_push"] = threading.get_ident()
        return self.push_result

    # shortcut
    def shortcut_by_installer(self):
        return self.installed

    def make_shortcuts(self, start_menu, desktop, run=None):
        self.calls.append(("make_shortcuts", start_menu, desktop))
        if not (start_menu or desktop):
            return StepResult(False, "Tick at least one place.")
        return self.shortcut_result

    # a study library
    def library_preview(self, home, settings, git=None):
        self.calls.append(("library_preview",))
        self.threads["library_preview"] = threading.get_ident()
        return self.preview

    def make_library(self, home, settings, preview, gate, *, identity=None, publish=None, git=None):
        self.calls.append(("make_library", preview, identity))
        self.threads["make_library"] = threading.get_ident()
        if self.block_library is not None:
            self.block_library.wait(10)
        if self.identity_wanted and identity is None:  # a fresh computer: git has no name and email, nothing was changed
            return StepResult(False, "Git needs your name and email address for the notes' history. Fill them in and try "
                                     "again.", needs_identity=True)
        if self.library_result.ok and publish is not None:  # the real one: after the settings are saved, before the gate is given back
            publish("library")
            self.threads["publish"] = threading.get_ident()
        self.made.set()
        return self.library_result

    def called(self, name: str) -> list[tuple]:
        return [call for call in self.calls if call[0] == name]


# ---- fixtures -----------------------------------------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def look(qapp):
    theme.apply(qapp, "dark")
    yield
    theme.apply(qapp, "dark")


@pytest.fixture
def bg():
    thread = Background()
    yield thread
    thread.stop()


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def steps(home):
    return FakeSteps(home)


class PhoneLine(MemoryLine):
    """The in-memory line with the one receipts call the window's phone pages read (the line on disk has it, as the window's
    own tests use it)."""

    def received_since(self, at: float) -> int:
        return 0


@pytest.fixture
def line():
    return PhoneLine()


@pytest.fixture
def world(monkeypatch):
    """What the step checks find on disk (the real checks read the engine's manifest and the folder's git state)."""
    found = dataclasses.make_dataclass("World", [("engine", bool, False), ("folder", bool, False)])()
    monkeypatch.setattr(setup_screen, "engine_problem",
                        lambda engine, device: None if found.engine else "The speech engine is not set up.")
    monkeypatch.setattr(setup_screen, "repo_problem",
                        lambda settings: None if found.folder else "That folder is not set up yet.")
    return found


class Env:
    """What the screen was given, recorded."""

    def __init__(self) -> None:
        self.rechecks = 0
        self.links: list[str] = []
        self.phone_opened = 0
        self.notes: list[str] = []
        self.saved: list[dict] = []
        self.asked: list[str] = []
        self.confirm = True
        self.picked = ""
        self.recheck_blocked = False
        self.add_words = "Added as number 1."
        self.refreshes: list[int] = []  # the thread of each search path refresh (the real one is never run by a screen test)

    def refresh_path(self) -> list[str]:
        self.refreshes.append(threading.get_ident())
        return []


@pytest.fixture
def env():
    return Env()


@pytest.fixture
def github():
    return FakeGitHub({("GET", BACKUP_PATH): response(200, {"private": True})})


def write_settings(home: Path, text: str) -> None:
    (home / "settings.env").write_bytes(text.encode("utf-8"))


@pytest.fixture
def make(qtbot, tmp_path, home, bg, steps, line, env, world):
    kept: list[QWidget] = []

    def build(settings_text: str | None = None, *, read_only: bool = False, marks=(), width: int = 1000, show: bool = True,
              **overrides):
        if settings_text is not None:
            write_settings(home, settings_text)
        for mark in marks:
            steps.add_mark(line, mark)

        def settings_of():
            try:
                return load_settings(home, {"USERPROFILE": str(tmp_path / "profile")})
            except Exception:
                return None

        def recheck():
            env.rechecks += 1
            return Recheck([], env.recheck_blocked, None, None)

        def add_link(text):
            env.links.append(text)
            if not text.strip().lower().startswith(("http://", "https://")):
                return "That isn't a link or a video file.", None
            url, *rest = text.split()
            line.add(url, "", again=rest[:1] == ["again"])
            snapshot = line.snapshot()
            item = next(i for i in ([snapshot.current] if snapshot.current else []) + snapshot.waiting + snapshot.failed
                        if i.url == url)
            return env.add_words, item.id

        options = dict(recheck=recheck, add_link=add_link, open_phone=lambda: setattr(env, "phone_opened", env.phone_opened + 1),
                       read_only_mode=read_only, steps=steps, poll_ms=10, submit=bg.submit, refresh_path=env.refresh_path,
                       choose_folder=lambda parent, start: env.picked,
                       open_note=lambda rel, folder=None: env.notes.append((rel, folder)), on_saved=env.saved.append)
        options.update(overrides)
        gate = options.pop("gate", WorkerGate())
        screen = setup_screen.SetupScreen(home, line, settings_of, gate, **options)
        qtbot.addWidget(screen)
        screen.resize(width, 760)
        if show:
            screen.show()
        screen.finished_count = []
        screen.left_count = []
        screen.finished.connect(lambda: screen.finished_count.append(1))
        screen.leave.connect(lambda: screen.left_count.append(1))
        kept.append(screen)
        return screen

    return build


def child(root, kind, name):
    found = root.findChild(kind, name)
    assert found is not None, name
    return found


def text_of(root, name) -> str:
    return child(root, QLabel, name).text()


def press(root, name) -> None:
    button = child(root, QPushButton, name)
    assert button.isEnabled(), name
    button.click()


def settle(qtbot, screen) -> None:
    qtbot.waitUntil(lambda: not screen.busy(), timeout=5000)
    qtbot.wait(40)  # the screen's own timer reads the last answer


def settled(qtbot, screen) -> None:
    settle(qtbot, screen)
    settle(qtbot, screen)


def state_word(screen, key: str) -> str:
    """A step's state as it is spoken: the end of its head's accessible name ("done", "needs you", "working", "to do", ...)."""
    return child(screen, QPushButton, f"stepHead{key.capitalize()}").accessibleName().rsplit(", ", 1)[1]


def done_all(steps, line, world) -> None:
    world.engine = True
    world.folder = True
    steps.add_mark(line, "test")


# ---- the first screen: place in the window, the question, steps kept -----------------------------------------------------

@pytest.fixture
def window_with_setup(qtbot, home, line, steps, env, make):
    """A window whose setup screens are built as the app builds them: through the window's own recheck, add and phone hooks.
    The window's start checks are the recorder's ``rechecks``."""
    def build(show_setup: bool, settings_text: str | None = "", marks=(), **kw):
        built: list = []
        if settings_text is not None:
            write_settings(home, settings_text)

        def factory(recheck, add_link, open_phone, open_note):
            screen = make(None, marks=marks, recheck=recheck, add_link=add_link, open_phone=open_phone,
                          open_note=open_note)
            built.append(screen)
            return screen

        def start_checks():
            env.rechecks += 1
            return Recheck([], False, None, None)

        window = MainWindow(line, ProgressBox(), [], True, lambda target: None, home, None, poll_ms=20,
                            setup_screen=factory, show_setup=show_setup, recheck=start_checks, **kw)
        qtbot.addWidget(window)
        window.show()
        window.built = built
        return window

    return build


def test_first_open_shows_setup(window_with_setup):
    window = window_with_setup(True)
    (screen,) = window.built
    assert window._stack.currentWidget() is screen and window._setup_page is screen
    assert screen.isVisible() and text_of(screen, "setupHeading") == "Set up Transcript Shelf"
    # no "FIRST SETUP" label, no question page, no intro paragraph, no mode text beside the heading, no state words
    for gone in ("setupLabel", "modeTitle", "setupIntro", "setupMode", "setupModeText", "stepStateEngine"):
        assert screen.findChild(QWidget, gone) is None, gone
    assert screen.findChild(QPushButton, "setupChange") is None and screen.findChild(QWidget, "modePage") is None
    # not asked for: the board stays in front
    other = window_with_setup(False)
    assert other.built == [] and other._stack.currentIndex() == 0 and other._setup_page is None


def test_steps_kept_across_close(qtbot, make, steps, line, world, home, env):
    world.folder = True
    first = make("")
    settled(qtbot, first)
    first.select("folder")
    press(first, "folderUse")  # keeping the suggested folder is a choice: it writes the mode mark
    settled(qtbot, first)
    first.select("shortcut")
    press(first, "shortcutAdd")
    settled(qtbot, first)
    first.select("phone")
    press(first, "phoneLater")
    first.close()
    second = make(None)  # the same working folder and line: a new window opens the screen again
    settled(qtbot, second)
    assert [state_word(second, key) for key in ("programs", "engine", "folder", "phone", "shortcut", "test")] == [
        "done", "to do", "done", "later", "done", "optional but recommended"]
    assert text_of(second, "setupCount") == "2 of 3 needed steps done"
    assert "KEEP_AS=folder" in (home / "settings.env").read_text(encoding="utf-8")
    assert steps.marks(line) == {"mode", "shortcut", "phone-later"}
    assert len(steps.called("save_values")) == 1  # the second screen found the mode marked and saved nothing


def test_the_two_ways_to_keep_transcripts_are_two_choices_in_the_folder_step(qtbot, make, steps, line, env, home):
    screen = make("")
    settled(qtbot, screen)
    screen.select("folder")
    assert text_of(screen, "folderModeFolderTitle") == "A folder" and text_of(screen, "folderModeLibraryTitle") == "A study library"
    assert text_of(screen, "folderModeFolderWords") == "Plain note files, one folder per site. Nothing else to install."
    assert text_of(screen, "folderModeLibraryWords") == ("The same notes with their own history, a table for Obsidian, and an "
                                                         "optional private backup on GitHub. Needs Git.")
    assert child(screen, QPushButton, "folderModeFolder").accessibleName() == "A folder"
    screen.select("programs")
    git_row = next(i for i in range(4) if text_of(screen, f"programName{i}") == "Git")
    assert text_of(screen, f"programWhy{git_row}") == "optional: needed for a study library"  # a folder needs no Git


def test_reopened_setup_shows_mode_read_only(qtbot, make, steps, line):
    folder = make("KEEP_AS=folder\n", read_only=True)
    settled(qtbot, folder)
    folder.select("folder")
    assert text_of(folder, "folderModeText") == "Transcripts are kept as a folder."
    assert child(folder, QWidget, "folderModeText").isVisible()
    assert not child(folder, QPushButton, "folderModeFolder").isVisible()
    press(folder, "setupBack")
    assert folder.left_count == [1]
    library = make("KEEP_AS=library\n", read_only=True)
    settled(qtbot, library)
    library.select("folder")
    assert text_of(library, "folderModeText") == "Transcripts are kept as a study library."
    assert steps.called("save_values") == []  # looking at it changes nothing


# ---- the engine step ---------------------------------------------------------------------------------------------------

def engine_panel(qtbot, make, steps, **kw):
    screen = make("KEEP_AS=folder\n", marks=("mode",), **kw)
    settled(qtbot, screen)
    screen.select("engine")
    return screen


SIZE = re.compile(r"Download the engine \((\d+(\.\d)?) (GB|MB)\)")


def test_device_saved_by_the_engine_setup_is_told_to_the_worker_even_when_the_clip_failed(qtbot, make, steps, world, env,
                                                                                         home):
    screen = engine_panel(qtbot, make, steps)
    screen.select_device("cpu")
    press(screen, "engineStart")
    # the setup stopped before it saved anything: the file still says gpu, and the worker is told nothing
    steps.engines[-1].finish(StepResult(False, "There is not enough free space for the speech engine."))
    qtbot.waitUntil(lambda: state_word(screen, "engine") == "needs you", timeout=3000)
    assert {"ENGINE_DEVICE": "cpu"} not in env.saved
    # the engine was set up and saved, then the test clip failed: the device is the new one, so the worker is told
    press(screen, "engineStart")
    write_values(home, {"ENGINE_DEVICE": "cpu"}, file_stamp(home))
    steps.engines[-1].finish(StepResult(False, "The engine ran but the test clip did not come out right. Run the setup again."))
    qtbot.waitUntil(lambda: {"ENGINE_DEVICE": "cpu"} in env.saved, timeout=3000)


def test_engine_step_suggests_by_driver_and_offers_processor_after_failed_check(qtbot, make, steps, world, env, home):
    # a driver and a card: the graphics card is chosen, named, and the button says what it will fetch
    screen = engine_panel(qtbot, make, steps)
    assert text_of(screen, "engineCard") == "Graphics card found: NVIDIA Made-up Card"
    assert screen.engine_device() == "gpu"
    gpu_text = child(screen, QPushButton, "engineStart").text()
    assert SIZE.fullmatch(gpu_text)
    assert not child(screen, QWidget, "engineNote").isVisible()
    screen.select_device("cpu")
    assert child(screen, QWidget, "engineNote").isVisible() and text_of(screen, "engineNote") == PROCESSOR_NOTE
    cpu_text = child(screen, QPushButton, "engineStart").text()
    assert SIZE.fullmatch(cpu_text) and cpu_text != gpu_text  # the processor's download is smaller
    assert steps.threads["card"] != threading.get_ident()  # nvidia-smi is asked on the background thread
    # no driver and no card: the processor is chosen, with its note
    steps.driver, steps.card = "cpu", None
    none = engine_panel(qtbot, make, steps)
    assert text_of(none, "engineCard") == "No NVIDIA graphics card found: the processor will be used."
    assert none.engine_device() == "cpu" and child(none, QWidget, "engineNote").isVisible()
    assert not child(none, QWidget, "engineProcessor").isVisible()
    # a failed graphics card check offers the processor right there, and only then
    steps.driver, steps.card = "gpu", "NVIDIA Made-up Card"
    failing = engine_panel(qtbot, make, steps)
    press(failing, "engineStart")
    run = steps.engines[-1]
    assert steps.called("start_engine") == [("start_engine", "gpu")]
    run.finish(StepResult(False, engine_setup._GRAPHICS_STOP, offer_processor=True))
    qtbot.waitUntil(lambda: child(failing, QWidget, "engineProcessor").isVisible(), timeout=3000)
    assert text_of(failing, "engineResult") == engine_setup._GRAPHICS_STOP
    assert state_word(failing, "engine") == "needs you"
    press(failing, "engineProcessor")
    assert steps.called("start_engine")[-1] == ("start_engine", "cpu") and failing.engine_device() == "cpu"
    write_values(home, {"ENGINE_DEVICE": "cpu"}, file_stamp(home))  # the engine setup saves it, as the real one does
    steps.engines[-1].finish(StepResult(True, "Engine works: a 3-second test clip came out as text in 1.4 s."))
    world.engine = True
    qtbot.waitUntil(lambda: state_word(failing, "engine") == "done", timeout=3000)
    assert not child(failing, QWidget, "engineProcessor").isVisible()
    assert {"ENGINE_DEVICE": "cpu"} in env.saved
    # a failure that does not offer it shows no button
    world.engine = False
    plain = engine_panel(qtbot, make, steps)
    press(plain, "engineStart")
    steps.engines[-1].finish(StepResult(False, "There is not enough free space for the speech engine."))
    qtbot.waitUntil(lambda: state_word(plain, "engine") == "needs you", timeout=3000)
    assert not child(plain, QWidget, "engineProcessor").isVisible()
    assert text_of(plain, "engineResult") == "There is not enough free space for the speech engine."


def test_engine_progress_read_on_the_timer_only(qtbot, make, steps, world, monkeypatch):
    main = threading.get_ident()
    wrote_from: list[int] = []
    real_plain = ui.plain

    def recording(widget, text):
        wrote_from.append(threading.get_ident())
        real_plain(widget, text)

    monkeypatch.setattr(ui, "plain", recording)
    screen = engine_panel(qtbot, make, steps)
    press(screen, "engineStart")
    run = steps.engines[-1]
    assert run.read_on <= {main}
    go = threading.Event()

    def engine_thread():  # the engine's own thread: it writes the run's fields and touches no widget
        go.wait(5)
        for done in (100, 400, 700):
            run.push(SetupStep("download", "python.zip", done, 700), f"downloading python.zip: {done} of 700 bytes")
            time.sleep(0.03)
        run.push(SetupStep("self-check", "", None, None), "checking the engine with a test clip")
        time.sleep(0.03)
        run.finish(StepResult(True, "Engine works: a 3-second test clip came out as text in 1.4 s."))

    thread = threading.Thread(target=engine_thread, name="first-setup-engine")
    thread.start()
    go.set()
    seen = []
    qtbot.waitUntil(lambda: seen.append(text_of(screen, "engineLabel")) or run.done, timeout=5000)
    thread.join(5)
    qtbot.wait(60)
    assert any("downloading python.zip" in text for text in seen)
    assert run.read_on == {main}, "the run was read off the main thread"
    assert set(wrote_from) == {main}, "a widget was written off the main thread"
    assert text_of(screen, "engineResult") == "Engine works: a 3-second test clip came out as text in 1.4 s."


def test_engine_bar_shows_the_files_bytes_and_a_second_press_starts_nothing(qtbot, make, steps, world):
    screen = engine_panel(qtbot, make, steps)
    press(screen, "engineStart")
    run = steps.engines[-1]
    run.push(SetupStep("download", "model.bin", 350, 700), "downloading model.bin: 350 of 700 bytes")
    qtbot.waitUntil(lambda: child(screen, QWidget, "engineBar").fraction() == 0.5, timeout=3000)
    assert text_of(screen, "engineLabel") == "downloading model.bin: 350 of 700 bytes"
    assert text_of(screen, "enginePercent") == "50%" and state_word(screen, "engine") == "working"
    assert not child(screen, QPushButton, "engineStart").isEnabled()
    child(screen, QPushButton, "engineStart").click()
    assert len(steps.called("start_engine")) == 1
    run.finish(StepResult(False, "A refusal."))
    qtbot.waitUntil(lambda: state_word(screen, "engine") == "needs you", timeout=3000)
    assert child(screen, QPushButton, "engineStart").isEnabled()  # it can be tried again


def test_a_refused_reservation_is_shown_as_it_came(qtbot, make, steps, world):
    screen = engine_panel(qtbot, make, steps)
    steps_start = steps.start_engine

    def refusing(home, settings, device, gate, **kw):
        run = steps_start(home, settings, device, gate, **kw)
        run.finish(StepResult(False, "A link is being transcribed. Wait for it to finish, then try again."))
        return run

    steps.start_engine = refusing
    press(screen, "engineStart")
    qtbot.waitUntil(lambda: text_of(screen, "engineResult").startswith("A link is being transcribed"), timeout=3000)
    assert state_word(screen, "engine") == "needs you"


# ---- programs ----------------------------------------------------------------------------------------------------------

def test_the_folder_step_says_it_waits_for_the_download_while_ytdlp_is_ahead(qtbot, make, steps, world):
    """Plan 4 design D11: one background job runs at a time, so a folder job pressed while the yt-dlp download runs waits
    behind it; the step says so, then says "Preparing the folder…" once its own job starts, then gives its result."""
    steps.ytdlp_found = False
    steps.rows_found = False
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    steps.hold_ytdlp = threading.Event()
    screen.select("programs")
    press(screen, "ytdlpGet")
    qtbot.waitUntil(lambda: bool(steps.called("fetch_ytdlp")), timeout=5000)
    screen.select("folder")
    press(screen, "folderUse")
    assert text_of(screen, "folderResult") == "Waiting for the yt-dlp download to finish, then preparing the folder…"
    assert not child(screen, QPushButton, "folderUse").isEnabled()
    qtbot.wait(100)
    assert not steps.called("prepare_folder")  # it really waits: nothing of the folder job has run behind the download
    hold_folder = threading.Event()
    original = steps.prepare_folder

    def held(*args, **kwargs):
        hold_folder.wait(10)
        return original(*args, **kwargs)

    steps.prepare_folder = held
    steps.hold_ytdlp.set()
    qtbot.waitUntil(lambda: text_of(screen, "folderResult") == "Preparing the folder…", timeout=5000)  # its own job started
    hold_folder.set()
    qtbot.waitUntil(lambda: bool(steps.called("prepare_folder")), timeout=5000)
    qtbot.waitUntil(lambda: text_of(screen, "folderResult") not in (
        "Preparing the folder…", "Waiting for the yt-dlp download to finish, then preparing the folder…"), timeout=5000)


def test_a_folder_job_with_nothing_ahead_says_preparing_the_folder(qtbot, make, steps, world):
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    hold = threading.Event()
    original = steps.prepare_folder

    def held(*args, **kwargs):
        hold.wait(10)
        return original(*args, **kwargs)

    steps.prepare_folder = held
    screen.select("folder")
    press(screen, "folderUse")
    assert text_of(screen, "folderResult") == "Preparing the folder…"
    hold.set()


def test_programs_rows_winget_and_ytdlp(qtbot, make, steps, world):
    steps.rows_found = False
    steps.ytdlp_found = False
    steps.git_found = False
    screen = make("KEEP_AS=library\n", marks=("mode",))
    settled(qtbot, screen)
    screen.select("programs")
    assert [text_of(screen, f"programName{i}") for i in range(4)] == ["FFmpeg and FFprobe", "yt-dlp", "Git", "Deno"]
    assert [text_of(screen, f"programTag{i}") for i in range(4)] == ["Missing", "Missing", "Missing", "Optional"]
    assert text_of(screen, "programWinget0") == "winget install --id Gyan.FFmpeg -e"
    assert text_of(screen, "programWinget3") == "winget install --id DenoLand.Deno -e"
    assert screen.findChild(QLabel, "programWinget1") is None or not screen.findChild(QLabel, "programWinget1").isVisible()
    assert state_word(screen, "programs") == "to do"  # missing: to do (walk 2026-12-02)
    press(screen, "programCopy0")
    assert QApplication.clipboard().text() == "winget install --id Gyan.FFmpeg -e"
    assert child(screen, QPushButton, "ytdlpGet").isVisible()
    press(screen, "ytdlpGet")
    settled(qtbot, screen)
    assert steps.called("fetch_ytdlp") and steps.threads["fetch_ytdlp"] != threading.get_ident()
    assert text_of(screen, "programsMessage") == "yt-dlp is installed."
    assert text_of(screen, "programTag1") == "Found" and not child(screen, QPushButton, "ytdlpGet").isVisible()
    # Check again looks again
    before = len(steps.called("program_rows"))
    steps.rows_found = steps.git_found = True
    press(screen, "programsCheck")
    settled(qtbot, screen)
    assert len(steps.called("program_rows")) == before + 1
    assert state_word(screen, "programs") == "done" and text_of(screen, "programTag0") == "Found"


def tag_colour(root, name) -> str:
    tag = child(root, QLabel, name)
    tag.ensurePolished()
    return tag.palette().color(QPalette.ColorRole.WindowText).name().upper()


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_a_missing_program_is_a_step_to_do_inside_the_open_row_too(qtbot, qapp, make, steps, world, mode):
    # Task 21e (Ariel's pick B, 2026-12-02): the folded row says "to do" for a missing program, so the open row says the
    # same: an empty ring, "Missing" in the plain text colour, "Optional" quieter still; red only for something that failed
    theme.apply(qapp, mode)
    t = theme.TOKENS[mode]
    steps.rows_found = steps.git_found = False
    steps.ytdlp_found = True
    screen = make("KEEP_AS=library\n", marks=("mode",))
    settled(qtbot, screen)
    screen.select("programs")
    rows = [(text_of(screen, f"programTag{i}"), child(screen, QWidget, f"programTick{i}").kind, tag_colour(screen, f"programTag{i}"))
            for i in range(4)]
    assert rows == [("Missing", "todo", t["text"]), ("Found", "done", t["ok"]), ("Missing", "todo", t["text"]),
                    ("Optional", "todo", t["muted"])]
    # the folder step's Git line is the same row
    library = folder_mode(qtbot, make, steps, world, mode="library")
    library.select("folder")
    assert child(library, QWidget, "folderGitTick").kind == "todo"
    assert (text_of(library, "folderGitTag"), tag_colour(library, "folderGitTag")) == ("Missing", t["text"])


# ---- Task 16b: new installs seen, the result line, where to paste, step states, tick buttons ------------------------------

def activation(screen, active: bool) -> None:
    """The window coming to the front (``active``) or another one taking its place: the events Qt gives a widget of the window
    (a real switch is tried once below)."""
    QApplication.sendEvent(screen, QEvent(QEvent.Type.WindowActivate if active else QEvent.Type.WindowDeactivate))


def test_check_again_reads_the_saved_search_path_first_on_the_main_thread(qtbot, make, steps, world, env):
    steps.rows_found = False
    asked_before: list[int] = []
    real = env.refresh_path

    def refresh():
        asked_before.append(len(steps.called("program_rows")))  # how many looks had been asked when the path was read
        return real()

    screen = make("KEEP_AS=folder\n", marks=("mode",), refresh_path=refresh)
    settled(qtbot, screen)
    assert asked_before == [0]  # the first look: the path was read before the look was handed over
    steps.rows_found = True  # an install made while the window was open
    press(screen, "programsCheck")
    settled(qtbot, screen)
    assert asked_before == [0, 1] and set(env.refreshes) == {threading.get_ident()}  # the main thread, never the background one
    assert state_word(screen, "programs") == "done"
    # a look asked while one is out waits for it, and reads the path again when it starts, not before
    steps.hold_rows = threading.Event()
    screen.refresh_checks()
    qtbot.waitUntil(lambda: len(steps.called("program_rows")) == 3, timeout=3000)
    screen.refresh_checks()
    assert len(asked_before) == 3
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert len(asked_before) == 4 and len(steps.called("program_rows")) == 4


def test_coming_back_to_the_front_looks_again_once(qtbot, make, steps, world, env):
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    base = len(steps.called("program_rows"))
    activation(screen, True)  # the window opening is the first activation: the look made at the start is enough
    settled(qtbot, screen)
    assert len(steps.called("program_rows")) == base
    activation(screen, False)  # another window in front
    settled(qtbot, screen)
    assert len(steps.called("program_rows")) == base
    steps.rows_found = False
    activation(screen, True)  # back: one look
    settled(qtbot, screen)
    assert len(steps.called("program_rows")) == base + 1 and len(env.refreshes) == base + 1
    assert state_word(screen, "programs") == "to do"
    activation(screen, True)  # activated again without having left: no second look
    settled(qtbot, screen)
    assert len(steps.called("program_rows")) == base + 1
    # while a look is out, coming back starts no second one (no pile of looks)
    activation(screen, False)
    steps.hold_rows = threading.Event()
    screen.refresh_checks()
    qtbot.waitUntil(lambda: len(steps.called("program_rows")) == base + 2, timeout=3000)
    activation(screen, True)
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert len(steps.called("program_rows")) == base + 2
    # a screen that is not showing (the board is in front) or is asking its first question looks at nothing
    screen.hide()
    activation(screen, False)
    activation(screen, True)
    settled(qtbot, screen)
    assert len(steps.called("program_rows")) == base + 2


def test_a_real_switch_between_two_windows_reaches_the_screen_inside_the_main_window(qtbot, window_with_setup, steps, world, env):
    """Not the stand-in event: the platform's own activation, delivered to a screen that is a child of the main window."""
    window = window_with_setup(True, "KEEP_AS=folder\n", marks=("mode",))
    (screen,) = window.built
    settled(qtbot, screen)
    window.activateWindow()
    qtbot.waitUntil(lambda: window.isActiveWindow(), timeout=3000)
    base = len(steps.called("program_rows"))
    other = QWidget()
    qtbot.addWidget(other)
    other.show()
    other.activateWindow()
    qtbot.waitUntil(lambda: other.isActiveWindow() and not window.isActiveWindow(), timeout=3000)
    window.activateWindow()
    qtbot.waitUntil(lambda: window.isActiveWindow(), timeout=3000)
    settled(qtbot, screen)
    assert len(steps.called("program_rows")) == base + 1


def test_coming_back_to_the_front_before_the_screen_has_shown_looks_at_nothing(qtbot, make, steps, world):
    screen = make("KEEP_AS=folder\n", marks=("mode",), show=False)  # not shown yet: nothing has been checked either
    activation(screen, False)
    activation(screen, True)
    settled(qtbot, screen)
    assert steps.called("program_rows") == [] and not screen.busy()


def test_a_program_installed_while_the_window_was_open_is_seen_when_it_comes_back(qtbot, make, steps, world):
    steps.rows_found = False
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    activation(screen, True)
    activation(screen, False)  # the person goes to PowerShell and installs FFmpeg there
    steps.rows_found = True
    activation(screen, True)
    settled(qtbot, screen)
    assert state_word(screen, "programs") == "done" and text_of(screen, "programTag0") == "Found"
    assert text_of(screen, "programsChecked") == "Checked just now: everything needed is found."


def test_check_again_says_it_ran_and_what_is_still_missing(qtbot, make, steps, world):
    steps.rows_found = False
    steps.hold_rows = threading.Event()  # the first look is held: nothing has been checked yet
    screen = make("KEEP_AS=library\n", marks=("mode",))
    label = child(screen, QLabel, "programsChecked")
    assert not label.isVisible()
    steps.hold_rows.set()
    settled(qtbot, screen)
    screen.select("programs")  # opened once the first result is in
    assert label.isVisible() and label.textFormat() == Qt.TextFormat.PlainText
    assert label.text() == "Checked just now: still missing FFmpeg and FFprobe."
    # One rule: the names are a comma list, with "and" before the last; when a name holds "and" itself (FFmpeg and FFprobe) the
    # "and" is set off by a comma, so it never reads as a third name or a join of two.
    for ytdlp, git, words in ((False, True, "FFmpeg and FFprobe, and yt-dlp"), (False, False, "FFmpeg and FFprobe, yt-dlp, and Git"),
                              (True, False, "FFmpeg and FFprobe, and Git")):
        steps.ytdlp_found, steps.git_found = ytdlp, git
        press(screen, "programsCheck")
        settled(qtbot, screen)
        assert label.text() == f"Checked just now: still missing {words}.", words
    steps.rows_found = True  # FFmpeg is found: two names that hold no "and" read as plain as ever
    steps.ytdlp_found = steps.git_found = False
    press(screen, "programsCheck")
    settled(qtbot, screen)
    assert label.text() == "Checked just now: still missing yt-dlp and Git."
    steps.ytdlp_found = True
    press(screen, "programsCheck")
    settled(qtbot, screen)
    assert label.text() == "Checked just now: still missing Git."
    steps.rows_found = steps.git_found = True
    press(screen, "programsCheck")
    settled(qtbot, screen)
    assert label.text() == "Checked just now: everything needed is found."  # Deno is still missing: optional, never "missing"
    assert text_of(screen, "programTag3") == "Optional"
    # Git in a folder is optional too
    steps.git_found = False
    folder = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, folder)
    assert text_of(folder, "programsChecked") == "Checked just now: everything needed is found."


def test_the_result_line_follows_an_automatic_check_and_a_broken_one(qtbot, make, steps, world):
    steps.rows_found = False
    steps.ytdlp_found = False
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    assert text_of(screen, "programsChecked") == "Checked just now: still missing FFmpeg and FFprobe, and yt-dlp."
    press(screen, "ytdlpGet")  # the look that follows the download is not a button press of Check again
    settled(qtbot, screen)
    assert text_of(screen, "programsChecked") == "Checked just now: still missing FFmpeg and FFprobe."
    steps.rows_error = True  # a look that broke must not leave an old answer standing as if it were new
    press(screen, "programsCheck")
    settled(qtbot, screen)
    assert text_of(screen, "programsChecked") == "Could not check just now. Try again."  # a retry can fix this one
    # a settings file that cannot be read is another matter: pressing again cannot help, so the words say what to fix
    steps.rows_error = False
    write_settings(screen._home, "NOT_A_NAME=1\n")
    press(screen, "programsCheck")
    settled(qtbot, screen)
    assert text_of(screen, "programsChecked") == setup_screen._NO_SETTINGS
    assert "Try again" not in text_of(screen, "programsChecked")


PASTE = "Paste it into PowerShell (press the Windows key, type PowerShell, press Enter), then come back here."


def pastes(screen) -> dict[str, str]:
    return {label.objectName(): label.text() for label in screen.findChildren(QLabel)
            if label.objectName().startswith("programPaste") and label.isVisible()}


def test_each_install_line_says_where_to_paste_it(qtbot, make, steps, world):
    steps.rows_found = False
    steps.ytdlp_found = False
    steps.git_found = False
    screen = make("KEEP_AS=library\n", marks=("mode",))
    settled(qtbot, screen)
    screen.select("programs")
    shown = pastes(screen)
    assert shown == {"programPaste0": PASTE, "programPaste2": PASTE, "programPaste3": PASTE}, shown  # not yt-dlp: no install line
    assert all(text_of(screen, f"programWinget{index}").startswith("winget install --id") for index in (0, 2, 3))
    assert all(child(screen, QLabel, name).textFormat() == Qt.TextFormat.PlainText for name in shown)
    # an install line that is not shown has no paste words either
    steps.rows_found = steps.git_found = True
    press(screen, "programsCheck")
    settled(qtbot, screen)
    assert set(pastes(screen)) == {"programPaste3"}  # only Deno is still missing, and still has its line


def test_deno_is_explained_in_plain_words(qtbot, make, steps, world):
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    screen.select("programs")
    assert text_of(screen, "programWhy3") == "Lets the downloader open YouTube videos. Other sites work without it."


def test_a_step_put_off_on_purpose_looks_settled_and_still_says_later(qtbot, make, steps, world):
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    assert state_word(screen, "phone") == "optional" and text_of(screen, "setupCount") == "1 of 3 needed steps done"
    done_ring = child(screen, QWidget, "stepTickPrograms")
    phone_ring = child(screen, QWidget, "stepTickPhone")
    assert phone_ring.grab().toImage() != done_ring.grab().toImage()  # an empty ring, not a filled one with a tick
    screen.select("phone")
    press(screen, "phoneLater")
    assert state_word(screen, "phone") == "later"  # the spoken state still tells it from done
    assert phone_ring.kind == done_ring.kind == "done"
    assert phone_ring.grab().toImage() == done_ring.grab().toImage()  # the tick, drawn as a done step's is
    assert summary(screen, "phone") == "Later" and text_of(screen, "setupCount") == "1 of 3 needed steps done"  # (never needed)
    assert head(screen, "phone").accessibleName() == "Phone inbox, later"


@pytest.mark.parametrize("width", [1000, 440])
def test_the_phone_step_shows_no_state_word_of_its_own_and_its_words_whole(qtbot, make, steps, world, width):
    screen = make("KEEP_AS=folder\n", marks=("mode",), width=width)
    settled(qtbot, screen)
    for later in (False, True):
        if later:
            press(screen, "phoneLater")
            settled(qtbot, screen)
        screen.select("phone")
        qtbot.wait(60)
        words = child(screen, QLabel, "phoneWords")
        assert words.isVisible() and words.text() == ("Share a post from your phone and it waits here next time. Needs a "
                                                      "GitHub account.")
        assert words.height() >= words.fontMetrics().height()  # wrapped to the room it has, never cut
        texts = [label.text() for label in body(screen, "phone").findChildren(QLabel) if label.isVisible()]
        assert texts and not any(text.isupper() for text in texts), texts  # no capital-letter state words
        assert child(screen, QPushButton, "phoneLater").text() == "Not now"  # today's later mark, in the design's words
        assert child(screen, QPushButton, "phoneLater").isVisible() is (not later)


def test_the_later_button_goes_once_phone_is_put_off_and_the_setup_button_stays(qtbot, make, steps, world, line):
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    screen.select("phone")
    assert child(screen, QPushButton, "phoneLater").isVisible() and child(screen, QPushButton, "phoneOpen").isVisible()
    press(screen, "phoneLater")
    assert "phone-later" in steps.marks(line)
    assert not child(screen, QPushButton, "phoneLater").isVisible()
    assert child(screen, QPushButton, "phoneOpen").isVisible()
    # reopened later with the mark already there: the button is not shown either
    again = make(None)
    settled(qtbot, again)
    again.select("phone")
    assert not child(again, QPushButton, "phoneLater").isVisible() and child(again, QPushButton, "phoneOpen").isVisible()


def test_the_shortcut_not_made_and_not_put_off_is_optional_and_a_required_step_is_to_do(qtbot, make, steps, world):
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    assert state_word(screen, "shortcut") == "optional" and state_word(screen, "phone") == "optional"
    assert state_word(screen, "engine") == "to do"  # a required step stays to do


def test_try_one_link_is_recommended_and_finish_does_not_wait_for_it(qtbot, window_with_setup, steps, world, line, env):
    world.engine = world.folder = True
    window = window_with_setup(True, "KEEP_AS=folder\n", marks=("mode",))
    (screen,) = window.built
    settled(qtbot, screen)
    assert state_word(screen, "test") == "optional but recommended"
    assert text_of(screen, "setupFooterText") == "Ready. The rest can wait."
    screen.select("test")
    words = text_of(screen, "testWords")
    assert words.startswith("Optional, but recommended:") and "whole path works" in words
    assert "needed to finish" not in words.lower() and "finish" not in words.lower()
    assert text_of(screen, "setupCount") == "3 of 3 needed steps done"  # (no Phone, no Shortcut, no link)
    press(screen, "setupFinish")  # no link tried: Finish still goes
    assert steps.called("finish") == [("finish",)] and screen.finished_count == [1]
    assert "test" not in steps.marks(line)


def test_try_one_link_states_still_follow_the_link(qtbot, make, steps, world, line):
    screen = three_done(qtbot, make, steps, world)
    assert state_word(screen, "test") == "optional but recommended"
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    qtbot.waitUntil(lambda: state_word(screen, "test") == "working", timeout=3000)
    item = worker_takes(line)
    line.done(item.id, filed_note(item.id))
    qtbot.waitUntil(lambda: state_word(screen, "test") == "done", timeout=3000)


TICK_LEFT = 19  # the tick is drawn from x = 9 for 10 pixels (settings_screen._ChoiceButton)


@pytest.mark.parametrize("width", [1000, 440])
@pytest.mark.parametrize("mode", ["dark", "light"])
def test_the_tick_buttons_fit_their_words_with_the_tick(qtbot, qapp, make, steps, world, mode, width, tmp_path):
    from PySide6.QtWidgets import QStyle, QStyleOptionButton

    theme.apply(qapp, mode)
    screen = make("KEEP_AS=folder\n", marks=("mode",), width=width)
    settled(qtbot, screen)
    screen.select("shortcut")
    qtbot.wait(60)
    seen = 0
    for name, words in (("shortcutStart", "In the Start menu"), ("shortcutDesktop", "On the desktop")):
        button = child(screen, QPushButton, name)
        assert button.text() == words and button.isVisible()
        for ticked in (True, False):
            button.setChecked(ticked)
            qtbot.wait(30)
            option = QStyleOptionButton()
            button.initStyleOption(option)
            contents = button.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, button)
            full = button.fontMetrics().horizontalAdvance(words)
            assert contents.width() >= full, (name, ticked, contents.width(), full)  # the whole label fits in what is left
            if ticked:
                assert contents.left() >= TICK_LEFT, (name, contents.left())  # and starts after the tick, not under it
            seen += 1
    assert seen == 4, "nothing was compared"
    # a label with more words than any here would not fit: the check can fail
    button = child(screen, QPushButton, "shortcutDesktop")
    button.setChecked(True)
    option = QStyleOptionButton()
    button.initStyleOption(option)
    contents = button.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, button)
    assert contents.width() < button.fontMetrics().horizontalAdvance("On the desktop, and in every folder you own, and more")
    out = os.environ.get("T16B_SHOTS_DIR")
    if out:
        child(screen, QPushButton, "shortcutStart").setChecked(True)
        qtbot.wait(40)
        assert body(screen, "shortcut").isVisible()
        shot = body(screen, "shortcut").grab()
        Path(out).mkdir(parents=True, exist_ok=True)
        assert shot.save(str(Path(out) / f"shortcut-both-ticked-{mode}-{width}.png"))


# ---- the folder step -----------------------------------------------------------------------------------------------------

def test_folder_step_prefills_picks_uses_and_asks_for_the_identity(qtbot, make, steps, world, env, home):
    screen = make("KEEP_AS=library\n", marks=("mode",))
    settled(qtbot, screen)
    screen.select("folder")
    edit = child(screen, QLineEdit, "folderEdit")
    assert Path(edit.text()) == steps.suggested_folder()
    assert not child(screen, QWidget, "folderNote").isVisible()  # the other-software note is a folder's
    env.picked = str(home / "picked")
    press(screen, "folderChoose")
    assert Path(edit.text()) == home / "picked"
    # a library with no git identity: the step asks, and nothing is done until it is given
    steps.folder_results = [StepResult(False, "Git needs your name and email to save the first commit.", needs_identity=True)]
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert steps.called("prepare_folder")[-1][1:] == (home / "picked", "library", None)
    assert child(screen, QWidget, "folderIdentityName").isVisible() and child(screen, QWidget, "folderIdentityEmail").isVisible()
    assert state_word(screen, "folder") == "to do"  # asking for a name is not a failure
    press(screen, "folderUse")  # still empty
    settled(qtbot, screen)
    assert len(steps.called("prepare_folder")) == 1 and text_of(screen, "folderResult") == "Type your name and email first."
    child(screen, QLineEdit, "folderIdentityName").setText("Made-up Name")
    child(screen, QLineEdit, "folderIdentityEmail").setText("made-up@example.invalid")
    world.folder = True
    steps.folder_results = [StepResult(True, "Folder ready. No backup yet: you can add one in Settings.", kept=("README.md",))]
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert steps.called("prepare_folder")[-1][3] == ("Made-up Name", "made-up@example.invalid")
    assert steps.threads["prepare_folder"] != threading.get_ident()  # git runs on the background thread
    assert text_of(screen, "folderResult") == ("Folder ready. No backup yet: you can add one in Settings. "
                                              "Left as it was: README.md.")
    assert state_word(screen, "folder") == "done" and not child(screen, QWidget, "folderIdentityName").isVisible()


def test_folder_mode_folder_step_says_other_software_and_asks_no_identity(qtbot, make, steps, world):
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    screen.select("folder")
    assert text_of(screen, "folderNote") == OTHER_SOFTWARE and child(screen, QWidget, "folderNote").isVisible()
    assert not child(screen, QWidget, "folderIdentity").isVisible()
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert steps.called("prepare_folder")[-1][2:] == ("folder", None)
    # a refusal is shown in the panel, the other steps carry on
    steps.folder_results = [StepResult(False, "That folder is inside Transcript Shelf's own files. Pick another folder.")]
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert text_of(screen, "folderResult") == "That folder is inside Transcript Shelf's own files. Pick another folder."
    assert state_word(screen, "folder") == "needs you"
    screen.select("shortcut")
    press(screen, "shortcutAdd")
    settled(qtbot, screen)
    assert state_word(screen, "shortcut") == "done"


# (The backup, and the test push with it, left setup: Settings holds the backup, and has no test push. Task 16c.)
#
# Retired with it, and the Settings test that covers the same behaviour (tests/test_settings_screen.py):
#
# - test_test_push_only_after_private_and_confirm, test_test_push_needs_the_folder_first,
#   test_the_test_push_is_for_the_folder_the_check_was_made_for: retired with the test push (Settings has none).
# - test_backup_address_reaches_the_worker_only_for_its_own_folder (an address must not reach the worker of another library,
#   so one library's history is never sent to a destination approved for another) is covered by
#     test_the_backup_test_uses_the_folder_the_worker_uses_not_the_one_just_saved
#       (:878, asserts `calls == [active]`: the repository the backup is probed in is the worker's own folder, not the one
#       saved for the next start) and by
#     test_save_tells_the_worker_what_it_wrote
#       (:931, asserts `told == [{"TRANSCRIPTS_REMOTE": HTTPS, ...}]`: the address reaches the worker only through Save) and
#       by test_a_new_backup_address_is_not_told_to_a_worker_in_another_folder_than_the_saved_one (Task 21, review finding 11:
#       Save with the saved and the active folders different writes the address and does not tell it to the worker).
#   Coverage gap, recorded: Settings has no test push, so "the push itself goes while the address is withheld from the
#   worker" has no counterpart; the push no longer exists.
# - test_a_pending_backup_check_is_dropped_when_the_mode_or_the_folder_changes (a stale privacy result is never accepted) is
#   covered by
#     test_a_test_result_for_an_address_that_was_edited_meanwhile_is_not_shown
#       (:846, holds the GitHub answer, edits the address, releases it, asserts `text_of(screen, "backupResult") == ""` and the
#       button enabled: the stale answer is dropped) and by
#     test_changing_the_address_clears_the_old_test_result (:834, asserts the old result is gone once the address changes).
#   Coverage gap, recorded: Settings has no mode change inside its backup test and its check is not tied to a folder being
#   replaced, so the mode half and the folder half of the old test have no counterpart.

# ---- phone, shortcut ----------------------------------------------------------------------------------------------------

def test_phone_step_opens_phone_setup_and_back_returns(qtbot, home, window_with_setup, line, steps, env, make, bg, github,
                                                       world, canary):
    def settings_factory():
        settings = load_settings(home, {"USERPROFILE": str(home)})
        return SettingsScreen(home, settings, submit=bg.submit, github=github, poll_ms=10, which=lambda name: None,
                              git=lambda *a, **k: Result(128, "", ""))

    window = window_with_setup(True, "KEEP_AS=folder\n", marks=("mode",), settings_screen=settings_factory)
    (screen,) = window.built
    settled(qtbot, screen)
    screen.select("phone")
    assert state_word(screen, "phone") == "optional"
    press(screen, "phoneOpen")  # the window's own hook: Settings' Phone setup, its back leading here
    page = window._settings_page
    assert page is not None and window._stack.currentWidget() is page
    assert page.phone_page.isVisible() and page.phone_page.backButton.text() == "‹ First setup"
    # a name and a key saved over there ...
    write_values(home, {"INBOX_REPO": "someone/made-up-inbox"}, file_stamp(home))
    credential.save(canary)
    page.phone_page.backButton.click()
    assert window._settings_page is None and window._stack.currentWidget() is screen
    qtbot.waitUntil(lambda: state_word(screen, "phone") == "done", timeout=3000)
    # on its own, the screen's button only calls the hook it was given
    other = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, other)
    other.select("phone")
    press(other, "phoneOpen")
    assert env.phone_opened == 1


def test_shortcut_step_installed_and_from_source(qtbot, make, steps, world, line):
    steps.installed = True
    done = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, done)
    done.select("shortcut")
    assert text_of(done, "shortcutInstalled") == "Made by the installer." and state_word(done, "shortcut") == "done"
    assert not child(done, QPushButton, "shortcutAdd").isVisible()
    steps.installed = False
    source = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, source)
    source.select("shortcut")
    assert state_word(source, "shortcut") == "optional"  # not made and not put off: optional, never "to do"
    assert child(source, QPushButton, "shortcutStart").isChecked()  # the Start menu is ticked, the desktop is not
    assert not child(source, QPushButton, "shortcutDesktop").isChecked()
    child(source, QPushButton, "shortcutStart").click()  # both off
    press(source, "shortcutAdd")
    settled(qtbot, source)
    assert steps.called("make_shortcuts")[-1] == ("make_shortcuts", False, False)
    assert text_of(source, "shortcutMessage") == "Tick at least one place." and "shortcut" not in steps.marks(line)
    child(source, QPushButton, "shortcutStart").click()
    press(source, "shortcutAdd")
    settled(qtbot, source)
    assert steps.called("make_shortcuts")[-1] == ("make_shortcuts", True, False)
    assert text_of(source, "shortcutMessage") == "Added to the Start menu and to the desktop."
    assert "shortcut" in steps.marks(line) and state_word(source, "shortcut") == "done"


# ---- try one link --------------------------------------------------------------------------------------------------------

def three_done(qtbot, make, steps, world, **kw):
    world.engine = True
    world.folder = True
    screen = make("KEEP_AS=folder\n", marks=("mode",), **kw)
    settled(qtbot, screen)
    screen.select("test")
    return screen


def test_try_one_link_refused_until_three_steps_done(qtbot, make, steps, world, env):
    steps.rows_found = False
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    screen.select("test")
    edit = child(screen, QLineEdit, "testEdit")
    edit.setText("not a link")
    press(screen, "testRun")
    assert text_of(screen, "testMessage") == "Paste a short public video link first."
    edit.setText(LINK)
    press(screen, "testRun")
    assert text_of(screen, "testMessage") == "Finish Programs, Speech engine, Transcripts folder first."
    assert env.rechecks == 0 and env.links == []
    steps.rows_found = True
    screen2 = three_done(qtbot, make, steps, world)
    world.engine = False  # one of the three breaks again
    screen2.refresh_checks()
    settled(qtbot, screen2)
    child(screen2, QLineEdit, "testEdit").setText(LINK)
    press(screen2, "testRun")
    assert text_of(screen2, "testMessage") == "Finish Speech engine first."
    assert env.links == []


def filed_note(item_id: int | None, title="How to tie a bowline knot", platform="tiktok", rel="tiktok/2026-11-27-a.md", at=None,
               folder=None):
    return FiledNote(rel, title, platform, (), time.time() if at is None else at, folder, item_id, "short")


def worker_takes(line, step="download"):
    item = line.next()
    line.set_step(item.id, step)
    return item


def test_try_one_link_filed_marks_test(qtbot, make, steps, world, env, line):
    screen = three_done(qtbot, make, steps, world)
    child(screen, QLineEdit, "testEdit").setText(f"  {LINK}  ")
    press(screen, "testRun")
    assert env.rechecks == 1 and env.links == [LINK]  # the start checks first (they start the worker), then the add
    item = line.snapshot().waiting[0]
    assert line.meta_get(FakeSteps.TEST_ITEM_KEY) == str(item.id)
    qtbot.waitUntil(lambda: child(screen, QWidget, "testBusy").isVisible(), timeout=3000)
    assert state_word(screen, "test") == "working"
    taken = worker_takes(line)
    qtbot.waitUntil(lambda: text_of(screen, "testBusy").startswith("download"), timeout=3000)
    # another note is filed later, by another link: the line says which one is this link's
    line.add("https://vm.tiktok.com/ZMother2/", "")
    line.done(taken.id, filed_note(taken.id, title=HOSTILE))
    line.next()
    line.done(2, filed_note(2, title="Someone else's talk", rel="tiktok/other.md", at=time.time() + 5))
    qtbot.waitUntil(lambda: filed_box_shown(screen), timeout=3000)
    assert text_of(screen, "testFiled") == f"Filed: {HOSTILE} (TikTok)."
    assert child(screen, QLabel, "testFiled").textFormat() == Qt.TextFormat.PlainText
    assert "test" in steps.marks(line) and state_word(screen, "test") == "done"
    qtbot.waitUntil(lambda: "test" not in open_keys(screen), timeout=3000)  # the step folds once its link is filed
    assert not child(screen, QPushButton, "testOpen").isVisible()  # a person cannot press it now
    click_head(screen, "test")  # the person opens the row again, and Open note is there to be pressed
    assert open_keys(screen) == ["test"] and child(screen, QPushButton, "testOpen").isVisible()
    child(screen, QPushButton, "testOpen").click()
    assert env.notes == [("tiktok/2026-11-27-a.md", None)]  # this link's note, not the other link's "tiktok/other.md"


def test_try_one_link_failed_shows_row_words_and_try_again(qtbot, make, steps, world, env, line):
    screen = three_done(qtbot, make, steps, world)
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    item = worker_takes(line)
    line.fail(item.id, "download", "Could not download that video. It may be private or removed.")
    qtbot.waitUntil(lambda: state_word(screen, "test") == "needs you", timeout=3000)
    assert text_of(screen, "testMessage") == "Could not download that video. It may be private or removed."
    assert "test" not in steps.marks(line)
    assert child(screen, QPushButton, "testRun").text() == "Try it again"
    press(screen, "testRun")
    assert env.links[-1] == f"{LINK} again"  # the failed link goes back in the line under the same number
    assert text_of(screen, "testMessage") == ""


def test_try_one_link_that_is_refused_is_not_followed(qtbot, make, steps, world, env, line):
    screen = three_done(qtbot, make, steps, world)
    env.recheck_blocked = True
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    assert text_of(screen, "testMessage") == ("Something still holds links back, so the test cannot run yet. Look at the "
                                              "notice on the board, fix it and try again.")
    assert env.links == [] and line.meta_get(FakeSteps.TEST_ITEM_KEY) is None


def test_the_windows_hooks_add_the_test_link_and_run_the_start_checks(qtbot, window_with_setup, steps, world, line, env):
    world.engine = world.folder = True
    window = window_with_setup(True, "KEEP_AS=folder\n", marks=("mode",))
    (screen,) = window.built
    settled(qtbot, screen)
    screen.select("test")
    child(screen, QLineEdit, "testEdit").setText("not a link at all")
    press(screen, "testRun")
    assert text_of(screen, "testMessage") == "Paste a short public video link first."
    child(screen, QLineEdit, "testEdit").setText("https://")  # shaped like a link, refused by the paste bar's own rules
    press(screen, "testRun")
    assert line.meta_get(FakeSteps.TEST_ITEM_KEY) is None and line.snapshot().waiting == []
    assert text_of(screen, "testMessage") != ""
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    (item,) = line.snapshot().waiting  # the paste bar's own path, not a copy of it
    assert (item.url, item.source) == (LINK, "paste")
    assert line.meta_get(FakeSteps.TEST_ITEM_KEY) == str(item.id)
    assert text_of(screen, "testMessage") == ""
    assert env.rechecks == 2  # once for each link that was shaped right, before the paste bar was asked


def test_finish_shows_board_and_marks_done(qtbot, window_with_setup, steps, world, line, env):
    window = window_with_setup(True, "KEEP_AS=folder\n", marks=("mode",))
    (screen,) = window.built
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Finish works once the three needed steps are done"
    press(screen, "setupFinish")
    assert text_of(screen, "setupFooterText") == "Still to do: Speech engine, Transcripts folder."  # the flash
    assert window._setup_page is screen
    assert steps.called("finish") == [] and screen.finished_count == []
    done_all(steps, line, world)
    screen.refresh_checks()
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Ready. The rest can wait."
    press(screen, "setupFinish")
    assert steps.called("finish") == [("finish",)] and line.meta_get(FakeSteps.SETUP_DONE_KEY) == "1"
    assert screen.finished_count == [1]
    assert window._setup_page is None and window._stack.currentIndex() == 0  # the board
    assert env.rechecks == 1  # the start checks ran again, which start the worker


# ---- Settings: Open first setup, Make it a study library ------------------------------------------------------------------

@pytest.fixture
def make_settings(qtbot, tmp_path, home, bg, github, steps):
    kept: list = []

    def build(text: str, *, git: bool = True, ask_convert=None, register: bool = True, **overrides):
        write_settings(home, text)
        settings = load_settings(home, {"USERPROFILE": str(tmp_path / "profile")})
        options = dict(submit=bg.submit, github=github, git=lambda *a, **k: Result(128, "", ""),
                       which=lambda name: "C:/made-up/git.exe" if git and name == "git" else None, poll_ms=10,
                       ask_unsaved=lambda parent: "cancel", ask_replace=lambda parent: False,
                       steps=steps, gate=WorkerGate(), ask_convert=ask_convert or (lambda parent, preview: False),
                       on_saved=lambda changes: kept_saved.append(changes))
        kept_saved: list = []
        options.update(overrides)
        screen = SettingsScreen(home, settings, **options)
        screen.saved_changes = kept_saved
        if register:  # a window that closes and deletes its Settings screen is the one that owns it
            qtbot.addWidget(screen)
        screen.resize(900, 800)
        screen.show()
        screen.left = []
        screen.leave.connect(screen.left.append)
        screen.opened_setup = []
        screen.open_setup.connect(lambda: screen.opened_setup.append(1))
        qtbot.waitUntil(lambda: not screen.busy(), timeout=5000)
        qtbot.wait(40)
        kept.append(screen)
        return screen

    return build


def test_make_library_button_only_in_folder_mode_with_git(qtbot, make_settings):
    shown = make_settings("KEEP_AS=folder\n", git=True)
    assert child(shown, QPushButton, "makeLibrary").isVisible()
    assert child(shown, QPushButton, "makeLibrary").text() == "Make it a study library…"
    for text, git in (("KEEP_AS=library\n", True), ("KEEP_AS=folder\n", False), ("", True)):
        screen = make_settings(text, git=git)
        assert not child(screen, QPushButton, "makeLibrary").isVisible(), (text, git)
    # Open first setup is always there
    for text in ("KEEP_AS=folder\n", "KEEP_AS=library\n", ""):
        screen = make_settings(text, git=False)
        button = child(screen, QPushButton, "openSetup")
        assert button.isVisible() and button.text() == "Open first setup…"
        button.click()
        assert screen.opened_setup == [1]


def test_make_library_preview_names_untracked_and_readme(qtbot, make_settings, steps, tmp_path):
    asked: list = []

    def ask(parent, preview):
        asked.append(preview)
        return False

    screen = make_settings("KEEP_AS=folder\n", ask_convert=ask)
    press(screen, "makeLibrary")
    qtbot.waitUntil(lambda: len(asked) == 1, timeout=5000)
    assert asked == [steps.preview] and steps.threads["library_preview"] != threading.get_ident()
    assert steps.called("make_library") == []  # Cancel changes nothing
    # the dialog says what will happen, by name
    dialog = setup_screen.LibraryPreviewDialog(steps.preview)
    texts = [label.text() for label in dialog.findChildren(QLabel)]
    joined = "\n".join(texts)
    assert "3 notes" in joined
    for name in ("CLAUDE.md", "how-to.md"):
        assert name in joined
    # what is left out is in a box of its own, every name of it, one to a line
    assert child(dialog, QPlainTextEdit, "libraryUntracked").toPlainText().splitlines() == ["notes.txt", "draft.md"]
    assert "README.md" in joined and "replaced" in joined
    assert {button.text() for button in dialog.findChildren(QPushButton)} == {"Convert", "Cancel"}
    kept = setup_screen.LibraryPreviewDialog(dataclasses.replace(steps.preview, readme="keep", untracked=(), resume=True))
    kept_text = "\n".join(label.text() for label in kept.findChildren(QLabel))
    assert "kept" in kept_text and "left out" in kept_text and "notes.txt" not in kept_text
    assert "pick up where" in kept_text  # a conversion that was cut short is finished, not started again
    # outside text is plain: a file name with markup is shown as the characters it is
    hostile = setup_screen.LibraryPreviewDialog(dataclasses.replace(steps.preview, untracked=(HOSTILE + ".txt",)))
    box = child(hostile, QPlainTextEdit, "libraryUntracked")
    assert box.toPlainText() == HOSTILE + ".txt" and box.isReadOnly()  # a plain-text box shows the characters, never markup
    dialog.deleteLater()
    kept.deleteLater()
    hostile.deleteLater()


def test_open_first_setup_from_settings_puts_the_setup_screen_in_its_place(qtbot, window_with_setup, make_settings, steps):
    def settings_factory():
        return make_settings("KEEP_AS=folder\n", register=False)

    window = window_with_setup(False, "KEEP_AS=folder\n", marks=("mode",), settings_screen=settings_factory)
    assert window._setup_page is None
    window._open_settings()
    settings_page = window._settings_page
    press(settings_page, "openSetup")
    assert window._settings_page is None  # Settings closed ...
    (screen,) = window.built
    assert window._setup_page is screen and window._stack.currentWidget() is screen  # ... and the setup screen is in front
    screen.leave.emit()
    assert window._setup_page is None and window._stack.currentIndex() == 0  # leaving it shows the board


def test_make_library_refused_preview_is_said_and_nothing_asked(qtbot, make_settings, steps):
    asked: list = []
    steps.preview = "That folder is already a git repository, so it was left as it is."
    screen = make_settings("KEEP_AS=folder\n", ask_convert=lambda parent, preview: asked.append(preview) or True)
    press(screen, "makeLibrary")
    qtbot.waitUntil(lambda: text_of(screen, "statusLine") == steps.preview, timeout=5000)
    assert asked == [] and steps.called("make_library") == []


def test_make_library_converts_on_its_own_thread_and_tells_the_worker(qtbot, make_settings, steps, home):
    screen = make_settings("KEEP_AS=folder\n", ask_convert=lambda parent, preview: True)
    steps.block_library = threading.Event()
    press(screen, "makeLibrary")
    qtbot.waitUntil(lambda: bool(steps.called("make_library")), timeout=5000)
    assert steps.called("make_library")[0][1] == steps.preview
    assert not child(screen, QPushButton, "makeLibrary").isEnabled()  # one conversion at a time
    assert screen.running_conversion() is not None and screen.saved_changes == []
    steps.block_library.set()
    qtbot.waitUntil(lambda: screen.running_conversion() is None, timeout=5000)
    qtbot.wait(40)
    assert steps.threads["make_library"] not in (threading.get_ident(), steps.threads["library_preview"])
    assert screen.saved_changes and all(each == LIBRARY_SAVED for each in screen.saved_changes)
    assert text_of(screen, "statusLine") == "Your notes are now a study library."
    # a conversion that fails changes nothing for the worker
    steps.library_result = StepResult(False, "A conversion is already running.")
    screen2 = make_settings("KEEP_AS=folder\n", ask_convert=lambda parent, preview: True)
    press(screen2, "makeLibrary")
    qtbot.waitUntil(lambda: text_of(screen2, "statusLine") == "A conversion is already running.", timeout=5000)
    assert screen2.saved_changes == []


IDENTITY = ("Made-up Name", "made-up@example.invalid")


def test_the_preview_dialog_asks_for_name_and_email_and_keeps_convert_off_until_both_are_given(qtbot, steps):
    plain = setup_screen.LibraryPreviewDialog(steps.preview)
    assert plain.findChild(QLineEdit, "libraryName") is None and plain.identity() is None
    dialog = setup_screen.LibraryPreviewDialog(steps.preview, ask_identity=True)
    name, email = child(dialog, QLineEdit, "libraryName"), child(dialog, QLineEdit, "libraryEmail")
    assert (name.placeholderText(), email.placeholderText()) == ("Your name", "you@example.com")
    assert text_of(dialog, "libraryIdentityLabel") == "YOUR NAME AND EMAIL, FOR THIS FOLDER'S HISTORY ONLY"
    convert = child(dialog, QPushButton, "libraryConvert")
    assert not convert.isEnabled() and dialog.identity() is None
    name.setText("Made-up Name")
    assert not convert.isEnabled()
    email.setText("   ")
    assert not convert.isEnabled()
    email.setText("made-up@example.invalid")
    assert convert.isEnabled() and dialog.identity() == IDENTITY
    name.setText("")
    assert not convert.isEnabled()
    for each in (plain, dialog):
        each.deleteLater()


def identity_seam(asked: list, answer):
    def ask(parent, preview, identity_needed=False):
        asked.append(identity_needed)
        return answer if identity_needed else True
    return ask


def test_a_convert_that_needs_the_git_identity_asks_for_it_and_passes_it_on(qtbot, make_settings, steps):
    steps.identity_wanted = True
    asked: list = []
    screen = make_settings("KEEP_AS=folder\n", ask_convert=identity_seam(asked, IDENTITY))
    press(screen, "makeLibrary")
    qtbot.waitUntil(lambda: text_of(screen, "statusLine") == "Your notes are now a study library.", timeout=5000)
    assert [call[2] for call in steps.called("make_library")] == [None, IDENTITY]  # the same preview, asked again with it
    assert asked == [False, True] and text_of(screen, "statusLine") == "Your notes are now a study library."
    # the person gives it up at the second question: the step's own words stay, nothing more is run
    steps.calls.clear()
    other = make_settings("KEEP_AS=folder\n", ask_convert=identity_seam([], False))
    press(other, "makeLibrary")
    qtbot.waitUntil(lambda: text_of(other, "statusLine").startswith("Git needs your name"), timeout=5000)
    assert len(steps.called("make_library")) == 1 and other.saved_changes == []
    assert child(other, QPushButton, "makeLibrary").isEnabled()


def test_a_missing_git_identity_is_asked_before_convert_when_the_steps_can_tell(qtbot, make_settings, steps):
    steps.identity_wanted = True
    steps.git_identity_missing = lambda home, git=None: True
    asked: list = []
    screen = make_settings("KEEP_AS=folder\n", ask_convert=identity_seam(asked, IDENTITY))
    press(screen, "makeLibrary")
    qtbot.waitUntil(lambda: LIBRARY_SAVED in screen.saved_changes, timeout=5000)
    assert asked == [True] and [call[2] for call in steps.called("make_library")] == [IDENTITY]


def test_a_conversion_goes_on_when_settings_is_closed(qtbot, home, line, make_settings, steps, github):
    told: list = []
    gate = steps.block_library = threading.Event()
    settings_screens: list = []

    def settings_factory():
        screen = make_settings("KEEP_AS=folder\n", ask_convert=lambda parent, preview: True, register=False)
        settings_screens.append(screen)
        return screen

    window = MainWindow(line, ProgressBox(), [], False, lambda target: None, home, None, poll_ms=20,
                        settings_screen=settings_factory, on_saved=told.append,
                        recheck=lambda: Recheck([], False, None, "library"))
    qtbot.addWidget(window)
    window.show()
    window._open_settings()
    (screen,) = settings_screens
    press(screen, "makeLibrary")
    qtbot.waitUntil(lambda: bool(steps.called("make_library")), timeout=5000)
    screen.leave.emit("")  # back to the board while it runs
    assert window._settings_page is None
    assert told == []
    gate.set()
    qtbot.waitUntil(lambda: told == [LIBRARY_SAVED], timeout=5000)
    qtbot.waitUntil(lambda: "study library" in window.replyLine.text(), timeout=3000)


# ---- the fix round: the folder the worker uses (8), publishing (9), mode lock (10), failed clip (15), Finish and the mode (16),
# the filed note (21, 22), the sealed check (23), the full list (25), Settings after (26) (the backup's tests went with the
# backup, see Task 16c) ---------------------------------------------------------------------------------------------------------

def test_a_failed_test_clip_keeps_both_recovery_buttons_even_when_the_engine_files_pass(qtbot, make, steps, world, env):
    screen = engine_panel(qtbot, make, steps)
    press(screen, "engineStart")
    world.engine = True  # the installation is whole: the engine check finds nothing wrong
    clip = "The engine ran but the test clip did not come out right. Run the setup again."
    steps.engines[-1].finish(StepResult(False, clip, offer_processor=True))
    qtbot.waitUntil(lambda: state_word(screen, "engine") == "needs you", timeout=3000)
    settled(qtbot, screen)  # the checks came back and said the engine is there
    assert state_word(screen, "engine") == "needs you" and text_of(screen, "engineResult") == clip
    assert child(screen, QPushButton, "engineStart").isVisible() and child(screen, QPushButton, "engineProcessor").isVisible()
    press(screen, "setupFinish")  # and Finish still needs it
    assert "Speech engine" in text_of(screen, "setupFooterText") and steps.called("finish") == []
    press(screen, "engineProcessor")  # a new run replaces the failure
    steps.engines[-1].finish(StepResult(True, "Engine works: a 3-second test clip came out as text in 1.4 s."))
    qtbot.waitUntil(lambda: state_word(screen, "engine") == "done", timeout=3000)
    assert not child(screen, QPushButton, "engineProcessor").isVisible()


def test_finish_does_not_accept_the_checks_of_the_previous_mode(qtbot, make, steps, world, line):
    world.engine = world.folder = True
    screen = make("KEEP_AS=folder\n", marks=("mode", "test"))
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Ready. The rest can wait."
    steps.hold_rows = threading.Event()  # the new mode's checks are held
    screen.select("folder")
    press(screen, "folderModeLibrary")
    press(screen, "setupFinish")
    assert steps.called("finish") == [] and screen.finished_count == []
    assert text_of(screen, "setupFooterText").startswith("Still to do:")
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Ready. The rest can wait."
    # a check that breaks leaves nothing of the earlier result to finish on
    steps.hold_rows = None
    steps.rows_error = True
    screen.refresh_checks()
    settled(qtbot, screen)
    press(screen, "setupFinish")
    assert steps.called("finish") == [] and text_of(screen, "setupFooterText").startswith("Still to do:")


def test_a_note_filed_without_a_filing_id_is_still_found_by_the_line(qtbot, make, steps, world, line):
    screen = three_done(qtbot, make, steps, world)  # a written X post: its filed row has no filing id
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    item = worker_takes(line)
    line.done(item.id, filed_note(None, title="A post's words", platform="x", rel="x/2026-11-27-a.md"))
    qtbot.waitUntil(lambda: filed_box_shown(screen), timeout=3000)
    assert text_of(screen, "testFiled") == "Filed: A post's words (X)." and "test" in steps.marks(line)


def test_two_notes_without_ids_are_not_guessed_between(qtbot, make, steps, world, line):
    screen = three_done(qtbot, make, steps, world)
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    item = worker_takes(line)
    line._filed.append(filed_note(None, title="Someone else's post", platform="x", rel="x/other.md", at=time.time() + 1))
    line.done(item.id, filed_note(None, title="Mine", platform="x", rel="x/mine.md"))
    qtbot.waitUntil(lambda: filed_box_shown(screen), timeout=3000)
    assert text_of(screen, "testFiled") == "Filed. Its note is in the transcripts folder."  # filed, and no name taken on a guess
    assert not child(screen, QPushButton, "testOpen").isVisibleTo(body(screen, "test")) and "test" in steps.marks(line)


def test_a_filing_the_day_after_the_link_was_added_is_still_its_own(qtbot, make, steps, world, line):
    yesterday = time.time() - 86400
    screen = three_done(qtbot, make, steps, world, wall=lambda: yesterday)  # the link was added the day before today
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    item = worker_takes(line)
    line.done(item.id, filed_note(item.id, title="Filed across midnight", at=yesterday + 10))
    qtbot.waitUntil(lambda: filed_box_shown(screen), timeout=3000)
    assert text_of(screen, "testFiled") == "Filed: Filed across midnight (TikTok)."


def test_a_link_that_left_the_line_unfiled_is_not_called_filed(qtbot, make, steps, world, line):
    screen = three_done(qtbot, make, steps, world)
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    line.remove(line.snapshot().waiting[0].id)  # taken off the board by hand
    qtbot.waitUntil(lambda: text_of(screen, "testMessage").startswith("The test link left the line without being filed."),
                    timeout=3000)
    assert "test" not in steps.marks(line)


def test_open_note_keeps_the_folder_the_note_was_filed_in(qtbot, make, steps, world, env, line, home, tmp_path):
    here = folder_key(load_settings(home, {"USERPROFILE": str(tmp_path / "profile")}).transcripts)
    screen = three_done(qtbot, make, steps, world)
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    item = worker_takes(line)
    line.done(item.id, filed_note(item.id, folder=here))
    qtbot.waitUntil(lambda: filed_box_shown(screen), timeout=3000)
    qtbot.waitUntil(lambda: "test" not in open_keys(screen), timeout=3000)  # the step folds once its link is filed
    click_head(screen, "test")  # the person opens it again, and Open note is there to be pressed
    assert open_keys(screen) == ["test"] and child(screen, QPushButton, "testOpen").isVisible()
    child(screen, QPushButton, "testOpen").click()
    assert env.notes == [("tiktok/2026-11-27-a.md", here)]
    # a note filed in another folder than the one in use now is not opened from here: the board's own rule
    elsewhere = make(None)
    settled(qtbot, elsewhere)
    elsewhere.select("test")
    elsewhere._test_view = setup_screen._TestView("done", "Filed: x (TikTok).", "tiktok/2026-11-27-a.md", "some-other-folder")
    elsewhere._refresh()
    open_note = child(elsewhere, QPushButton, "testOpen")
    assert not open_note.isEnabled() and "Filed in another transcripts folder" in html.unescape(open_note.toolTip())


def test_the_windows_open_note_from_setup_uses_the_boards_cross_folder_check(qtbot, home, line, tmp_path):
    opened: list = []
    repo = tmp_path / "t"
    window = MainWindow(line, ProgressBox(), [], False, opened.append, home, repo, poll_ms=20)
    qtbot.addWidget(window)
    window.show()
    window._open_note_from_setup("tiktok/2026-11-27-a.md", "some-other-folder")
    assert opened == []  # a row from another folder: nothing opens
    window._open_note_from_setup("tiktok/2026-11-27-a.md", folder_key(repo))
    assert opened == [repo / "tiktok" / "2026-11-27-a.md"]


def test_the_sealed_checks_do_not_ask_credential_manager_without_an_inbox(qtbot, make, steps, world, monkeypatch, canary):
    asked: list = []
    real_exists = credential.exists

    def exists():
        asked.append(1)
        raise AssertionError("Credential Manager was asked with no inbox name saved")

    monkeypatch.setattr(credential, "exists", exists)
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    screen.refresh_checks()
    settled(qtbot, screen)
    assert asked == [] and state_word(screen, "phone") == "optional" and state_word(screen, "programs") == "done"  # the checks came back
    credential.save(canary)  # the per-test entry (never the real one)
    monkeypatch.setattr(credential, "exists", lambda: asked.append(1) or real_exists())
    saved = make("KEEP_AS=folder\nINBOX_REPO=someone/made-up-inbox\n", marks=("mode",))
    settled(qtbot, saved)
    assert asked and state_word(saved, "phone") == "done"  # with an inbox name it is asked (existence only)


def test_the_preview_lists_every_left_out_file_in_a_scrollable_box(qtbot, steps):
    names = tuple(f"draft-{number:02d}.txt" for number in range(1, 26))
    dialog = setup_screen.LibraryPreviewDialog(dataclasses.replace(steps.preview, untracked=names))
    dialog.show()
    qtbot.addWidget(dialog)
    box = child(dialog, QPlainTextEdit, "libraryUntracked")
    assert box.toPlainText().splitlines() == list(names)  # the twenty-first, and the twenty-fifth, are there
    assert box.verticalScrollBar().maximum() > 0  # more than the box shows: it scrolls
    assert not any("more" in label.text() for label in dialog.findChildren(QLabel))
    none = setup_screen.LibraryPreviewDialog(dataclasses.replace(steps.preview, untracked=()))
    assert none.findChild(QPlainTextEdit, "libraryUntracked") is None
    none.deleteLater()


def test_make_library_waits_for_the_folder_the_worker_uses(qtbot, make_settings, steps, home, tmp_path):
    saved_folder, active = tmp_path / "folder-b", tmp_path / "folder-a"
    screen = make_settings(f"KEEP_AS=folder\nTRANSCRIPTS_PATH={saved_folder}\n", active_folder=active,
                           ask_convert=lambda parent, preview: True)
    press(screen, "makeLibrary")
    assert text_of(screen, "statusLine") == "Restart Transcript Shelf to use the new folder first."
    assert steps.called("library_preview") == [] and steps.called("make_library") == []
    # a folder typed and not saved is not the folder to convert either
    same = make_settings(f"KEEP_AS=folder\nTRANSCRIPTS_PATH={saved_folder}\n", active_folder=saved_folder,
                         ask_convert=lambda parent, preview: True)
    child(same, QLineEdit, "transcriptsEdit").setText(str(active))
    press(same, "makeLibrary")
    assert text_of(same, "statusLine") == "Save or undo the folder change first."
    assert steps.called("library_preview") == []
    child(same, QLineEdit, "transcriptsEdit").setText(str(saved_folder))
    press(same, "makeLibrary")
    qtbot.waitUntil(lambda: bool(steps.called("make_library")), timeout=5000)  # saved, shown and in use alike: it goes


def test_the_conversion_publishes_the_mode_and_the_cleared_address_from_its_own_thread(qtbot, make_settings, steps):
    seen: list[tuple[int, dict]] = []
    screen = make_settings("KEEP_AS=folder\n", ask_convert=lambda parent, preview: True, poll_ms=10,
                           on_saved=lambda changes: seen.append((threading.get_ident(), dict(changes))))
    press(screen, "makeLibrary")
    qtbot.waitUntil(lambda: bool(steps.called("make_library")), timeout=5000)
    screen._timer.stop()  # nothing reads the conversion's end: what follows is the step's own publish
    assert steps.made.wait(5)
    assert seen and seen[0][1] == LIBRARY_SAVED  # one call with both values, before the gate was given back
    assert seen[0][0] == steps.threads["make_library"] != threading.get_ident()  # on the conversion's thread, no widget
    screen._timer.start()


def test_a_finished_conversion_nobody_has_read_goes_to_the_window_on_close(qtbot, home, line, make_settings, steps):
    told: list = []
    settings_screens: list = []

    def settings_factory():
        screen = make_settings("KEEP_AS=folder\n", ask_convert=lambda parent, preview: True, register=False)
        settings_screens.append(screen)
        return screen

    window = MainWindow(line, ProgressBox(), [], False, lambda target: None, home, None, poll_ms=20,
                        settings_screen=settings_factory, on_saved=told.append,
                        recheck=lambda: Recheck([], False, None, "library"))
    qtbot.addWidget(window)
    window.show()
    window._open_settings()
    (screen,) = settings_screens
    steps.block_library = threading.Event()
    press(screen, "makeLibrary")
    qtbot.waitUntil(lambda: bool(steps.called("make_library")), timeout=5000)
    screen._timer.stop()  # the conversion ends in the moment before the screen's own timer reads it
    steps.block_library.set()
    assert steps.made.wait(5)
    qtbot.waitUntil(lambda: screen._conversion.done, timeout=5000)
    assert screen.running_conversion() is not None  # finished, not yet read: still handed on
    screen.leave.emit("")
    assert window._settings_page is None
    qtbot.waitUntil(lambda: told == [LIBRARY_SAVED], timeout=5000)
    qtbot.waitUntil(lambda: "study library" in window.replyLine.text(), timeout=3000)


def test_settings_shows_the_library_controls_once_the_conversion_worked(qtbot, make_settings, steps):
    screen = make_settings("KEEP_AS=folder\nTRANSCRIPTS_REMOTE=https://github.com/someone/old-address.git\n",
                           ask_convert=lambda parent, preview: True)
    assert not screen.sections["backup"].isVisible()
    assert child(screen, QLabel, "programNameGit").text() == "Git (optional)"
    assert "plain files" in text_of(screen, "transcriptsNote")
    press(screen, "makeLibrary")
    qtbot.waitUntil(lambda: LIBRARY_SAVED in screen.saved_changes, timeout=5000)
    qtbot.wait(60)
    assert screen.sections["backup"].isVisible() and child(screen, QLineEdit, "backupEdit").text() == ""  # none yet, as promised
    assert child(screen, QLabel, "programNameGit").text() == "Git"
    assert "git repository" in text_of(screen, "transcriptsNote")
    assert not screen.has_changes()  # the cleared address is what is saved, so Save asks about nothing


# ---- outside text ---------------------------------------------------------------------------------------------------------

def test_outside_text_shown_plain(qtbot, make, steps, world, line, env):
    steps.card = HOSTILE
    screen = three_done(qtbot, make, steps, world)
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    item = worker_takes(line)
    line.fail(item.id, "download", HOSTILE)
    qtbot.waitUntil(lambda: state_word(screen, "test") == "needs you", timeout=3000)
    seen = []
    for label in screen.findChildren(QLabel):
        if HOSTILE in label.text():
            seen.append(label.objectName())
            assert label.textFormat() == Qt.TextFormat.PlainText, label.objectName()
            assert label.text() in (HOSTILE, f"{HOSTILE} · ready") or label.text().endswith(HOSTILE), label.text()
    assert {"engineCard", "testMessage", "stepSummaryEngine"} <= set(seen), seen  # all were found, so the check is not empty
    # the filed title, the folder text and the failure of the clip all go through the same helper
    line.retry(item.id)
    taken = worker_takes(line)
    line.done(taken.id, filed_note(taken.id, title=HOSTILE))
    qtbot.waitUntil(lambda: filed_box_shown(screen), timeout=3000)
    assert child(screen, QLabel, "testFiled").textFormat() == Qt.TextFormat.PlainText
    assert child(screen, QLabel, "testFiled").text() == f"Filed: {HOSTILE} (TikTok)."
    steps.folder_results = [StepResult(False, HOSTILE)]
    screen.select("folder")
    press(screen, "folderUse")
    settled(qtbot, screen)
    result = child(screen, QLabel, "folderResult")
    assert result.text() == HOSTILE and result.textFormat() == Qt.TextFormat.PlainText


# ---- how the states look: contrast, a spoken name for each state, every state drawn ----------------------------------------

@pytest.mark.parametrize("mode", ["dark", "light"])
def test_state_colours_pass_their_contrast(mode):
    t = theme.TOKENS[mode]
    text_pairs = [("ok", "win"), ("ok", "sel"), ("danger", "win"), ("danger", "sel"), ("muted", "win"), ("muted", "sel"),
                  ("accentText", "win"), ("accentText", "sel"), ("warn", "win"), ("text", "sel"), ("ok", "panel"),
                  ("danger", "panel"), ("onAccent", "accent"), ("muted", "bar")]
    failures = {pair: round(contrast(t[pair[0]], t[pair[1]]), 2) for pair in text_pairs if contrast(t[pair[0]], t[pair[1]]) < 4.5}
    assert not failures, failures
    # the parts that show a state without words: the mark's box, the selected row's bar, the bar's blocks (3:1)
    part_pairs = [("ok", "win"), ("danger", "win"), ("accentText", "win"), ("accentText", "sel"), ("fill", "track"),
                  ("lead", "track")]
    failures = {pair: round(contrast(t[pair[0]], t[pair[1]]), 2) for pair in part_pairs if contrast(t[pair[0]], t[pair[1]]) < 3}
    assert not failures, failures
    assert len(text_pairs) == 14 and len(part_pairs) == 6


def test_every_state_is_seen_and_spoken_not_one_alone(qtbot, make, steps, world, line):
    steps.rows_found = False
    screen = make("KEEP_AS=folder\n", marks=("mode", "phone-later"))
    settled(qtbot, screen)
    names = {"engine": "Speech engine", "folder": "Transcripts folder", "programs": "Programs", "test": "Try one link",
             "phone": "Phone inbox", "shortcut": "Shortcut"}
    for key in KEYS:
        word = state_word(screen, key)
        assert word in {"done", "needs you", "working", "to do", "later", "optional", "optional but recommended"}
        assert head(screen, key).accessibleName() == f"{names[key]}, {word}", key  # the head says it in words
        assert summary(screen, key)  # and in the summary
    # and what is seen differs by state: a filled ring with a tick, a ring in the danger colour, a turning one, an empty one
    def picture(key):
        return child(screen, QWidget, f"stepTick{key.capitalize()}").grab().toImage()

    # a missing program is a step not done yet, never "needs you" (the design's table has no Needs you for Programs; Ariel's
    # walk 2026-12-02 saw a fresh account open on a red Programs row): an empty ring and plain words, like the others
    assert [ring_kind(screen, key) for key in ("engine", "folder", "programs", "phone")] == ["todo", "todo", "todo", "done"]
    assert state_word(screen, "programs") == "to do"
    assert summary(screen, "programs").endswith((" is missing", " are missing"))
    assert child(screen, QWidget, "stepSummaryPrograms").property("tone") != "bad"
    assert picture("engine") == picture("folder") == picture("programs")  # the same state looks the same
    assert picture("engine") != picture("phone")  # an empty ring, a filled one with a tick (every kind: the ring test)
    press(screen, "setupFinish")  # the screen has nothing to say about a step in colour alone: the footer names them too
    assert "Speech engine" in text_of(screen, "setupFooterText")
    world.engine = world.folder = True
    steps.rows_found = True
    screen.refresh_checks()
    settled(qtbot, screen)
    assert head(screen, "programs").accessibleName() == "Programs, done"
    assert ring_kind(screen, "programs") == "done" and picture("programs") == picture("phone")


STATES = ["programs-missing", "programs-found", "engine-idle", "engine-busy", "engine-failed", "engine-done",
          "folder-folder", "folder-library-identity", "phone-later", "shortcut", "test-idle", "test-busy", "test-done",
          "test-failed", "ready", "read-only"]


@pytest.mark.parametrize("width", [1000, 440])
@pytest.mark.parametrize("mode", ["dark", "light"])
def test_every_state_draws_in_both_themes_and_narrow(qtbot, qapp, make, steps, world, line, env, mode, width, tmp_path):
    theme.apply(qapp, mode)
    out = os.environ.get("T16_SHOTS_DIR")
    folder_out = Path(out) if out else tmp_path / "shots"
    folder_out.mkdir(parents=True, exist_ok=True)
    seen = {}
    for state in STATES:
        screen = state_screen(state, qtbot, make, steps, world, line, env, width)
        qtbot.wait(60)
        image = screen.grab().toImage()
        colours = {image.pixel(x, y) for x in range(0, image.width(), 7) for y in range(0, image.height(), 7)}
        assert len(colours) > 6, f"{state} drew almost nothing"
        # nothing is wider than the window: the panel never scrolls sideways and the list fits
        for area in screen.findChildren(QScrollArea, "setupScroll"):
            assert area.horizontalScrollBar().maximum() == 0, state
        assert screen.minimumSizeHint().width() <= max(width, 400), (state, screen.minimumSizeHint())
        assert image.save(str(folder_out / f"{state}-{mode}-{width}.png")), f"{state} was not saved"
        seen[state] = len(colours)
        screen.close()
    assert len(seen) == len(STATES)


def state_screen(state, qtbot, make, steps, world, line, env, width):
    steps.rows_found = state != "programs-missing"
    steps.ytdlp_found = state != "programs-missing"
    for key in list(line._meta):
        del line._meta[key]
    line._items.clear()  # each state starts from an empty line
    line._queue.clear()
    line._filed.clear()
    world.engine = state in ("engine-done", "ready") or state.startswith("test")
    world.folder = state == "ready" or state.startswith("test")
    marks = ("mode",) + (("phone-later",) if state == "phone-later" else ())
    mode = "library" if state == "folder-library-identity" else "folder"
    read_only = state == "read-only"
    if state == "ready":
        marks += ("test",)
    screen = make(f"KEEP_AS={mode}\n", marks=marks, width=width, read_only=read_only)
    settled(qtbot, screen)
    if state.startswith("programs"):
        screen.select("programs")
    elif state.startswith("engine"):
        screen.select("engine")
        if state in ("engine-busy", "engine-failed"):
            press(screen, "engineStart")
            run = steps.engines[-1]
            if state == "engine-busy":
                run.push(SetupStep("download", "model.bin", 350, 700), "downloading model.bin: 350 of 700 bytes")
            else:
                run.finish(StepResult(False, engine_setup._GRAPHICS_STOP, offer_processor=True))
            qtbot.wait(80)
    elif state.startswith("folder"):
        screen.select("folder")
        if state == "folder-library-identity":
            steps.folder_results = [StepResult(False, "Git needs your name and email to save the first commit.",
                                               needs_identity=True)]
            press(screen, "folderUse")
            settled(qtbot, screen)
    elif state == "phone-later":
        screen.select("phone")
    elif state == "shortcut":
        screen.select("shortcut")
    elif state.startswith("test"):
        screen.select("test")
        if state != "test-idle":
            child(screen, QLineEdit, "testEdit").setText(LINK)
            press(screen, "testRun")
            item = worker_takes(line)
            if state == "test-done":
                line.done(item.id, filed_note(item.id))
            elif state == "test-failed":
                line.fail(item.id, "download", "Could not download that video. It may be private or removed.")
            qtbot.wait(80)
    elif state == "ready":
        screen.select("test")
    return screen


# ---- Task 16c: one list, one step open at a time ----------------------------------------------------------------------------

KEYS = ("engine", "folder", "programs", "test", "phone", "shortcut")
ENGINE_OK = StepResult(True, "Engine works: a 3-second test clip came out as text in 1.4 s.")
SPOKEN = {"done": "done", "problem": "needs you", "busy": "working", "todo": "to do", "later": "later",
          "optional": "optional", "recommended": "optional but recommended"}


def head(screen, key):
    return child(screen, QPushButton, f"stepHead{key.capitalize()}")


def body(screen, key):
    return child(screen, QWidget, f"stepBody{key.capitalize()}")


def summary(screen, key) -> str:
    return text_of(screen, f"stepSummary{key.capitalize()}")


def ring_kind(screen, key) -> str:
    return child(screen, QWidget, f"stepTick{key.capitalize()}").kind


def open_keys(screen) -> list[str]:
    return [key for key in KEYS if body(screen, key).isVisible()]


def click_head(screen, key) -> None:
    head(screen, key).click()


def filed_box_shown(screen) -> bool:
    """The box that says the test link was filed is showing in its step (the step itself folds once the link is filed)."""
    return child(screen, QWidget, "testDone").isVisibleTo(body(screen, "test"))


def folder_mode(qtbot, make, steps, world, marks=("mode",), mode="folder", **kw):
    screen = make(f"KEEP_AS={mode}\n", marks=marks, **kw)
    settled(qtbot, screen)
    return screen


def test_the_needed_steps_come_first_in_engine_folder_programs_order(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    widgets = [head(screen, key) for key in KEYS] + [child(screen, QLabel, "setupLaterLabel")]
    names = [w.objectName() for w in sorted(widgets, key=lambda w: w.mapTo(screen, QPoint(0, 0)).y())]
    assert names == ["stepHeadEngine", "stepHeadFolder", "stepHeadPrograms", "setupLaterLabel", "stepHeadTest",
                     "stepHeadPhone", "stepHeadShortcut"]
    assert text_of(screen, "setupLaterLabel") == "WHEN YOU WANT THEM"
    assert text_of(screen, "setupHeading") == "Set up Transcript Shelf"


def test_only_one_step_is_open_at_a_time(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    click_head(screen, "programs")
    assert open_keys(screen) == ["programs"]
    click_head(screen, "phone")  # opening one closes the other
    assert open_keys(screen) == ["phone"]
    click_head(screen, "phone")  # clicking the open one closes it: none is open
    assert open_keys(screen) == []
    click_head(screen, "engine")
    assert open_keys(screen) == ["engine"]


def test_the_first_unfinished_needed_step_opens_when_the_screen_shows(qtbot, make, steps, world, line):
    assert open_keys(folder_mode(qtbot, make, steps, world)) == ["engine"]
    world.engine = True
    assert open_keys(folder_mode(qtbot, make, steps, world, marks=())) == ["folder"]
    world.folder = True
    steps.rows_found = False
    assert open_keys(folder_mode(qtbot, make, steps, world, marks=())) == ["programs"]  # list order: engine, folder, programs
    steps.rows_found = True  # all three done: Try one link, unless it is done
    assert open_keys(folder_mode(qtbot, make, steps, world, marks=())) == ["test"]
    steps.add_mark(line, "test")
    assert open_keys(folder_mode(qtbot, make, steps, world, marks=())) == []


def test_a_finished_open_step_folds_and_the_next_opens(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    assert open_keys(screen) == ["engine"]
    press(screen, "engineStart")
    world.engine = True
    steps.engines[-1].finish(ENGINE_OK)
    qtbot.waitUntil(lambda: open_keys(screen) == ["folder"], timeout=3000)
    assert ring_kind(screen, "engine") == "done" and not body(screen, "engine").isVisible()
    # and when the next one finishes in its turn, the one after it
    world.folder = True
    press(screen, "folderUse")
    qtbot.waitUntil(lambda: open_keys(screen) == ["test"], timeout=3000)  # Programs was done from the first look


def test_a_step_finishing_while_another_is_open_moves_nothing(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    press(screen, "engineStart")
    click_head(screen, "phone")  # the person goes to another row while the engine downloads
    assert open_keys(screen) == ["phone"]
    world.engine = True
    steps.engines[-1].finish(ENGINE_OK)
    qtbot.waitUntil(lambda: ring_kind(screen, "engine") == "done", timeout=3000)
    settled(qtbot, screen)
    assert open_keys(screen) == ["phone"]  # the engine finished closed: its tick changed, nothing opened or closed
    click_head(screen, "phone")  # none open; a step finishing now opens nothing either
    world.folder = True
    screen.refresh_checks()
    settled(qtbot, screen)
    assert ring_kind(screen, "folder") == "done" and open_keys(screen) == []


def test_carry_on_while_it_downloads_opens_the_next_step_and_keeps_the_download(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    carry = child(screen, QPushButton, "engineCarry")
    assert not carry.isVisible()  # only while it downloads
    press(screen, "engineStart")
    run = steps.engines[-1]
    assert carry.isVisible()
    press(screen, "engineCarry")
    assert open_keys(screen) == ["folder"]  # the next unfinished needed step
    assert not run.done and screen._engine_run is run  # the download goes on
    run.push(SetupStep("download", "model.bin", 430, 1000), "downloading model.bin")
    qtbot.waitUntil(lambda: summary(screen, "engine") == "Downloading · 43%", timeout=3000)  # the row's summary shows it
    assert ring_kind(screen, "engine") == "working"


def test_the_count_says_n_of_3_needed_steps(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    track = child(screen, QWidget, "setupCountTrack")
    assert text_of(screen, "setupCount") == "1 of 3 needed steps done" and track.fraction() == pytest.approx(1 / 3)
    world.engine = True
    screen.refresh_checks()
    settled(qtbot, screen)
    assert text_of(screen, "setupCount") == "2 of 3 needed steps done" and track.fraction() == pytest.approx(2 / 3)
    world.folder = True
    screen.refresh_checks()
    settled(qtbot, screen)
    assert text_of(screen, "setupCount") == "3 of 3 needed steps done" and track.fraction() == 1
    steps.add_mark(screen._line, "phone-later")  # a step of the second group never counts
    screen._refresh()
    assert text_of(screen, "setupCount") == "3 of 3 needed steps done"


def test_the_free_space_the_engine_step_states_is_what_the_engine_setup_requires(qtbot, make, steps, world, tmp_path, monkeypatch):
    """End-of-plan review, F3: the step said "about 1.1 GB free" (the download), then the setup refused below 4 GB. The words
    now come from ``engine_setup.space_needed`` for the device chosen, the value the refusal uses."""
    import re

    screen = folder_mode(qtbot, make, steps, world)
    figures = {}
    for device in ("gpu", "cpu"):
        screen.select_device(device)
        words = text_of(screen, "engineWords")
        shown = re.search(r"about (\d+) GB free", words)
        assert shown is not None, words
        figures[device] = int(shown.group(1))
        assert figures[device] * 1_000_000_000 == engine_setup.space_needed(device)
        # the same figure as the refusal at the setup's first step, for the same device
        monkeypatch.setattr(engine_setup, "_free_space", lambda path, need=engine_setup.space_needed(device): need - 1)
        with pytest.raises(engine_setup._Stop) as refused:
            engine_setup._check_space(tmp_path / "engine", device)
        assert f"about {figures[device]} GB free" in str(refused.value)
        # what the download is stays said as a download, and is not what must be free
        assert f"{setup_screen.size_words(engine_setup.download_total(device))} is downloaded" in words
        assert f"about {setup_screen.size_words(engine_setup.download_total(device))} free" not in words
    assert figures["gpu"] != figures["cpu"]  # the processor's engine needs less room, and the step follows the choice
    monkeypatch.setattr(engine_setup, "space_needed", lambda device: 7_000_000_000)  # one value, read when the step is drawn
    screen._refresh()
    assert "about 7 GB free" in text_of(screen, "engineWords")


def test_each_rows_summary_follows_its_state(qtbot, make, steps, world, line, home, tmp_path):
    steps.card = HOSTILE
    screen = folder_mode(qtbot, make, steps, world)
    gpu, cpu = (setup_screen.size_words(engine_setup.download_total(device)) for device in ("gpu", "cpu"))
    assert gpu != cpu
    assert summary(screen, "engine") == f"{gpu}, downloads once"
    screen.select_device("cpu")
    assert summary(screen, "engine") == f"{cpu}, downloads once"  # the size by the device chosen
    assert f"{cpu} is downloaded" in text_of(screen, "engineWords")  # and in the step, as what is downloaded
    screen.select_device("gpu")
    assert summary(screen, "folder") == "Pick where notes go"
    assert summary(screen, "programs") == "All found"
    assert (summary(screen, "test"), summary(screen, "phone"), summary(screen, "shortcut")) == (
        "Optional · recommended", "Optional · needs GitHub", "Not made")
    # the engine, while it works: one phrase per stage
    press(screen, "engineStart")
    run = steps.engines[-1]
    for step, words in ((SetupStep("download", "model.bin", 430, 1000), "Downloading · 43%"),
                        (SetupStep("python", "", None, None), "Unpacking"),
                        (SetupStep("packages", "", None, None), "Installing"),
                        (SetupStep("self-check", "", None, None), "Checking with a test clip")):
        run.push(step, "words from the run")
        qtbot.waitUntil(lambda words=words: summary(screen, "engine") == words, timeout=3000)
        assert ring_kind(screen, "engine") == "working"
    run.finish(StepResult(False, "There is not enough free space for the speech engine.\nFree some and try again."))
    qtbot.waitUntil(lambda: ring_kind(screen, "engine") == "problem", timeout=3000)
    assert summary(screen, "engine") == "Needs you: There is not enough free space for the speech engine."
    # done: the card by its name, set as the characters it is
    press(screen, "engineStart")
    world.engine = True
    steps.engines[-1].finish(ENGINE_OK)
    qtbot.waitUntil(lambda: ring_kind(screen, "engine") == "done", timeout=3000)
    shown = child(screen, QLabel, "stepSummaryEngine")
    assert shown.text() == f"{HOSTILE} · ready" and shown.textFormat() == Qt.TextFormat.PlainText
    steps.driver, steps.card = "cpu", None
    plain = make("KEEP_AS=folder\nENGINE_DEVICE=cpu\n", marks=("mode",))  # no card, and the engine was set up for the processor
    settled(qtbot, plain)
    assert summary(plain, "engine") == "Processor · ready"
    # the folder, by its last two parts, for a folder and for a library
    profile = tmp_path / "profile"
    saved = load_settings(home, {"USERPROFILE": str(profile)}).transcripts
    tail = "projects\\transcripts"  # the default folder is USERPROFILE\projects\transcripts: its last two parts, written out
    assert str(saved).endswith("\\" + tail)
    world.folder = True
    assert summary(folder_mode(qtbot, make, steps, world, marks=()), "folder") == f"A folder · {tail}"
    assert summary(folder_mode(qtbot, make, steps, world, mode="library", marks=()), "folder") == f"A study library · {tail}"
    # programs: one missing by name, then how many
    steps.rows_found = False
    one = folder_mode(qtbot, make, steps, world, marks=())
    assert summary(one, "programs") == "FFmpeg and FFprobe is missing"
    steps.ytdlp_found = False
    assert summary(folder_mode(qtbot, make, steps, world, marks=()), "programs") == "2 are missing"
    steps.rows_found = steps.ytdlp_found = True
    # phone and shortcut
    steps.installed = True
    phone_later = folder_mode(qtbot, make, steps, world, marks=("mode", "phone-later"))
    assert summary(phone_later, "phone") == "Later" and summary(phone_later, "shortcut") == "Made by the installer"
    steps.installed = False
    made = folder_mode(qtbot, make, steps, world, marks=("mode", "shortcut"))
    assert summary(made, "shortcut") == "Made"
    # Try one link: working, didn't work, worked
    world.engine = world.folder = True
    link = folder_mode(qtbot, make, steps, world, marks=())
    link.select("test")
    child(link, QLineEdit, "testEdit").setText(LINK)
    press(link, "testRun")
    qtbot.waitUntil(lambda: summary(link, "test") == "Working on it", timeout=3000)
    item = worker_takes(line)
    line.fail(item.id, "download", "Could not download that video. It may be private or removed.")
    qtbot.waitUntil(lambda: summary(link, "test") == "Didn't work", timeout=3000)
    press(link, "testRun")
    item = worker_takes(line)
    line.done(item.id, filed_note(item.id))
    qtbot.waitUntil(lambda: summary(link, "test") == "Worked", timeout=3000)


def test_a_long_summary_is_cut_to_fit_and_its_full_words_are_the_tooltip(qtbot, make, steps, world):
    steps.card = "Made-up Graphics Card With A Very Long Name " * 6
    world.engine = True
    screen = folder_mode(qtbot, make, steps, world)
    full = f"{steps.card} · ready"
    label = child(screen, QLabel, "stepSummaryEngine")
    assert label.text() == full  # the words themselves are whole
    assert label.shown_text().endswith("…") and 0 < len(label.shown_text()) < len(full)  # what is drawn is cut with an ellipsis
    assert full in html.unescape(head(screen, "engine").toolTip())  # the full words, as plain text
    assert label.minimumSizeHint().width() <= 40  # a long summary never widens the window
    short = child(screen, QLabel, "stepSummaryFolder")
    assert short.shown_text() == short.text() == "Pick where notes go"


def test_no_row_opens_folds_or_pops_before_the_first_look_lands(qtbot, make, steps, world):
    steps.hold_rows = threading.Event()  # the first look is held
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    qtbot.wait(100)
    assert [summary(screen, key) for key in KEYS] == ["Checking…"] * 6
    assert [ring_kind(screen, key) for key in KEYS] == ["todo"] * 6  # an empty ring each
    assert text_of(screen, "setupCount") == "Checking…" and open_keys(screen) == []
    click_head(screen, "engine")  # nothing is known yet: a click opens nothing
    assert open_keys(screen) == [] and screen._animator.active() == 0
    assert all(child(screen, QWidget, f"stepTick{key.capitalize()}").scale == 1 for key in KEYS)
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert open_keys(screen) == ["engine"] and summary(screen, "programs") == "All found"
    assert text_of(screen, "setupCount") == "1 of 3 needed steps done"


def test_a_mode_change_keeps_the_rows_until_the_new_look_lands(qtbot, make, steps, world, line):
    world.engine = world.folder = True
    screen = folder_mode(qtbot, make, steps, world)
    click_head(screen, "folder")
    shown = {key: summary(screen, key) for key in KEYS}
    assert text_of(screen, "setupCount") == "3 of 3 needed steps done" and shown["folder"].startswith("A folder")
    steps.hold_rows = threading.Event()  # the new mode's look is out
    press(screen, "folderModeLibrary")
    qtbot.wait(100)
    assert {key: summary(screen, key) for key in KEYS} == shown  # each row keeps what it last showed
    assert text_of(screen, "setupCount") == "3 of 3 needed steps done" and open_keys(screen) == ["folder"]
    assert [ring_kind(screen, key) for key in KEYS[:3]] == ["done"] * 3 and screen._animator.active() == 0
    assert text_of(screen, "setupFooterText") == "Finish works once the three needed steps are done"  # not "Ready" yet
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert summary(screen, "folder").startswith("A study library") and text_of(screen, "setupFooterText") == (
        "Ready. The rest can wait.")
    assert open_keys(screen) == ["folder"]  # nothing moved: the folder had not finished, it was done before


def test_a_working_step_is_skipped_when_the_next_one_opens(qtbot, make, steps, world):
    steps.rows_found = False  # Programs is not done
    screen = folder_mode(qtbot, make, steps, world)
    assert open_keys(screen) == ["engine"]
    press(screen, "engineStart")  # the engine is working
    click_head(screen, "folder")
    world.folder = True
    press(screen, "folderUse")
    qtbot.waitUntil(lambda: open_keys(screen) != ["folder"], timeout=3000)
    assert open_keys(screen) == ["programs"]  # the engine still works: it is skipped, the next unfinished one opens
    assert ring_kind(screen, "engine") == "working"


def test_an_opened_row_is_scrolled_into_view(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world, width=900)
    screen.resize(900, 340)
    qtbot.wait(60)
    scroll = child(screen, QScrollArea, "setupScroll")
    assert scroll.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff  # never sideways
    click_head(screen, "shortcut")
    qtbot.waitUntil(lambda: scroll.verticalScrollBar().value() > 0, timeout=3000)
    qtbot.waitUntil(lambda: not screen._ensure_pending, timeout=3000)  # the list has settled

    def top() -> int:
        return head(screen, "shortcut").mapTo(scroll.viewport(), QPoint(0, 0)).y()

    assert 0 <= top() < scroll.viewport().height()
    bottom = body(screen, "shortcut").mapTo(scroll.viewport(), QPoint(0, 0)).y() + body(screen, "shortcut").height()
    assert bottom <= scroll.viewport().height() + 2  # and as much of its content as fits
    click_head(screen, "engine")  # a row near the top scrolls back
    qtbot.waitUntil(lambda: head(screen, "engine").mapTo(scroll.viewport(), QPoint(0, 0)).y() >= 0, timeout=3000)


def test_no_mode_mark_saves_folder_at_first_show_without_the_mark(qtbot, make, steps, line, env, home):
    screen = make("")  # a fresh settings file says library, and nobody has chosen
    settled(qtbot, screen)
    assert steps.called("save_values") == [("save_values", {"KEEP_AS": "folder"})]
    assert "KEEP_AS=folder" in (home / "settings.env").read_text(encoding="utf-8")
    assert {"KEEP_AS": "folder"} in env.saved and steps.marks(line) == set()  # told, and no mark written
    assert child(screen, QPushButton, "folderModeFolder").isChecked()
    assert steps.called("program_rows")[0] == ("program_rows", "folder")  # Programs never listed Git as needed


def test_reopened_setup_with_no_mode_mark_saves_nothing(qtbot, make, steps, line, env, home):
    screen = make("KEEP_AS=library\n", read_only=True)  # an install marked done without the screen
    settled(qtbot, screen)
    assert steps.called("save_values") == [] and env.saved == [] and steps.marks(line) == set()
    assert "KEEP_AS=library" in (home / "settings.env").read_text(encoding="utf-8")
    assert text_of(screen, "folderModeText") == "Transcripts are kept as a study library."


def test_a_failed_first_save_shows_the_files_mode_and_the_message(qtbot, make, steps, line, env):
    steps.save_problem = "The settings file could not be written, so nothing was saved."
    screen = make("KEEP_AS=library\n")
    settled(qtbot, screen)
    click_head(screen, "folder")
    assert child(screen, QPushButton, "folderModeLibrary").isChecked()  # the mode the file holds
    assert not child(screen, QPushButton, "folderModeFolder").isChecked()
    assert text_of(screen, "folderModeMessage") == steps.save_problem
    assert steps.marks(line) == set() and env.saved == []
    assert steps.called("program_rows")[0] == ("program_rows", "library")  # the steps use the mode the file holds


def test_a_picked_mode_is_marked_and_survives_a_restart_before_use_this_folder(qtbot, make, steps, line, env, home):
    first = make("")
    settled(qtbot, first)
    click_head(first, "folder")
    press(first, "folderModeLibrary")  # a choice the person makes saves and marks at once
    settled(qtbot, first)
    assert "mode" in steps.marks(line) and "KEEP_AS=library" in (home / "settings.env").read_text(encoding="utf-8")
    first.close()
    second = make(None)  # leaves to install Git and comes back
    settled(qtbot, second)
    second.select("folder")
    assert child(second, QPushButton, "folderModeLibrary").isChecked()
    assert [call[1] for call in steps.called("save_values")] == [{"KEEP_AS": "folder"}, {"KEEP_AS": "library"}]


def test_changing_the_mode_in_the_folder_step_saves_at_once_and_programs_checks_again(qtbot, make, steps, world, env):
    screen = folder_mode(qtbot, make, steps, world)
    screen.select("folder")
    before = len(steps.called("program_rows"))
    press(screen, "folderModeLibrary")
    settled(qtbot, screen)
    assert steps.called("save_values")[-1] == ("save_values", {"KEEP_AS": "library"}) and {"KEEP_AS": "library"} in env.saved
    assert len(steps.called("program_rows")) > before and steps.called("program_rows")[-1] == ("program_rows", "library")
    screen.select("programs")
    git_row = next(i for i in range(4) if text_of(screen, f"programName{i}") == "Git")
    assert text_of(screen, f"programWhy{git_row}") == "Keeps the history of your notes, and the backup."
    # a change that cannot be saved is said, and the choice shows the file's mode
    steps.save_problem = "The settings file could not be written, so nothing was saved."
    screen.select("folder")
    press(screen, "folderModeFolder")
    assert text_of(screen, "folderModeMessage") == steps.save_problem
    assert child(screen, QPushButton, "folderModeLibrary").isChecked() and not child(screen, QPushButton, "folderModeFolder").isChecked()


def test_use_this_folder_writes_the_mode_mark(qtbot, make, steps, world, line):
    screen = make("")  # the suggested folder was kept: nothing was ever chosen
    settled(qtbot, screen)
    assert steps.marks(line) == set()
    screen.select("folder")
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert steps.marks(line) == {"mode"} and steps.called("prepare_folder")[-1][2] == "folder"


def test_the_mode_cannot_change_once_a_test_link_has_run(qtbot, make, steps, world, env, line):
    screen = three_done(qtbot, make, steps, world)
    screen.select("folder")
    assert child(screen, QPushButton, "folderModeLibrary").isVisible() and child(screen, QPushButton, "folderModeLibrary").isEnabled()
    screen.select("test")
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    screen.select("folder")
    assert not child(screen, QPushButton, "folderModeLibrary").isVisible()  # the two choices show as text now
    assert "The mode can't change once a test link has run." in text_of(screen, "folderModeText")
    saves = len(steps.called("save_values"))
    screen._pick_mode("library")  # not by a call either
    assert len(steps.called("save_values")) == saves
    reopened = make(None)  # the link's number is kept, so it is still locked
    settled(qtbot, reopened)
    reopened.select("folder")
    assert not child(reopened, QPushButton, "folderModeFolder").isVisible()


def test_a_library_without_git_shows_gits_install_line_in_the_folder_step(qtbot, make, steps, world):
    steps.git_found = False
    screen = folder_mode(qtbot, make, steps, world, mode="library")
    screen.select("folder")
    assert text_of(screen, "folderGitName") == "Git" and child(screen, QWidget, "folderGit").isVisible()
    assert text_of(screen, "folderGitWinget") == "winget install --id Git.Git -e"
    assert text_of(screen, "folderGitPaste") == setup_screen._PASTE_WORDS  # the same row Programs shows
    press(screen, "folderGitCopy")
    assert QApplication.clipboard().text() == "winget install --id Git.Git -e"
    # a folder needs no Git, and a Git that is found shows no line
    steps.git_found = True
    found = folder_mode(qtbot, make, steps, world, mode="library", marks=())
    found.select("folder")
    assert found.findChild(QWidget, "folderGit") is None
    steps.git_found = False
    plain = folder_mode(qtbot, make, steps, world, mode="folder", marks=())
    plain.select("folder")
    assert plain.findChild(QWidget, "folderGit") is None
    press(plain, "folderModeLibrary")  # choosing a library brings it
    settled(qtbot, plain)
    assert child(plain, QWidget, "folderGit").isVisible()


def test_the_backup_is_not_in_setup_and_the_ready_words_point_to_settings(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world, mode="library")
    screen.select("folder")
    for name in ("backupEdit", "backupTest", "backupResult"):
        assert screen.findChild(QWidget, name) is None, name
    assert screen.findChild(QWidget, "backupGroup") is None
    steps.folder_results = [StepResult(True, setup_steps._LIBRARY_READY)]
    world.folder = True
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert text_of(screen, "folderResult") == "Folder ready. No backup yet: you can add one in Settings."
    parameters = inspect.signature(setup_screen.SetupScreen).parameters  # the parameters only the backup used are gone
    assert {"confirm_push", "github", "active_folder", "git"}.isdisjoint(parameters) and "first_open" in parameters


def test_an_early_finish_names_what_is_left(qtbot, make, steps, world, line):
    screen = folder_mode(qtbot, make, steps, world)
    assert text_of(screen, "setupFooterText") == "Finish works once the three needed steps are done"
    press(screen, "setupFinish")  # it looks inactive but takes a press
    assert text_of(screen, "setupFooterText") == "Still to do: Speech engine, Transcripts folder."
    assert steps.called("finish") == [] and screen.finished_count == []
    assert child(screen, QPushButton, "setupFinish").property("ready") == "false"
    done_all(steps, line, world)
    screen.refresh_checks()
    settled(qtbot, screen)
    assert child(screen, QPushButton, "setupFinish").property("ready") == "true"
    press(screen, "setupFinish")
    assert steps.called("finish") == [("finish",)] and screen.finished_count == [1]


def test_reopened_from_settings_shows_the_mode_as_text_and_no_motion(qtbot, make, steps, world, line, monkeypatch):
    monkeypatch.setattr(motion, "reduced", lambda: False)  # motion on: first prove that it plays
    first = make("", first_open=True)
    assert first._animator.active() > 0 and any(r.graphicsEffect() is not None for r in first.findChildren(motion.Rise))
    first.close()
    steps.add_mark(line, "mode")
    saves = len(steps.called("save_values"))
    reopened = make("KEEP_AS=folder\n", read_only=True)  # the app passes first_open only while setup is not done
    assert text_of(reopened, "setupHeading") == "Setup" and head(reopened, "folder").isVisible()
    assert all(r.graphicsEffect() is None for r in reopened.findChildren(motion.Rise))  # the first open does not play
    assert child(reopened, QPushButton, "setupBack").isVisible()
    settled(qtbot, reopened)
    reopened.select("folder")
    assert text_of(reopened, "folderModeText") == "Transcripts are kept as a folder."
    assert not child(reopened, QPushButton, "folderModeFolder").isVisible()
    assert not child(reopened, QPushButton, "folderModeLibrary").isVisible()
    assert len(steps.called("save_values")) == saves  # the reopened screen never saves the mode
    assert text_of(reopened, "setupFooterText") == "Still to do: Speech engine, Transcripts folder."  # the footer as today


def test_a_failed_first_look_ends_checking_and_opens_programs(qtbot, make, steps, world):
    steps.rows_error = True
    screen = folder_mode(qtbot, make, steps, world)
    assert "Checking…" not in [summary(screen, key) for key in KEYS]
    assert text_of(screen, "setupCount") == "0 of 3 needed steps done"
    assert summary(screen, "programs") == setup_screen._NOT_CHECKED and ring_kind(screen, "programs") == "todo"
    assert open_keys(screen) == ["programs"] and text_of(screen, "programsChecked") == setup_screen._NOT_CHECKED
    steps.rows_error = False
    press(screen, "programsCheck")  # Check again asks once more
    settled(qtbot, screen)
    assert summary(screen, "programs") == "All found" and text_of(screen, "setupCount") == "1 of 3 needed steps done"
    # a settings file that cannot be read: today's message, and nothing is saved
    broken = make("NOT_A_NAME=1\n")
    settled(qtbot, broken)
    assert summary(broken, "programs") == setup_screen._NO_SETTINGS and open_keys(broken) == ["programs"]
    assert text_of(broken, "setupFooterText") == setup_screen._NO_SETTINGS and steps.called("save_values") == []


def test_the_footer_words_follow_the_finish_rule(qtbot, make, steps, world, line):
    steps.hold_rows = threading.Event()
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    qtbot.wait(60)
    assert text_of(screen, "setupFooterText") == "Finish works once the three needed steps are done"  # before the look
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Finish works once the three needed steps are done"
    done_all(steps, line, world)
    screen.refresh_checks()
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Ready. The rest can wait."
    steps.hold_rows = threading.Event()  # the mode changes: Finish would name what is left, so the words never say Ready
    screen.select("folder")
    press(screen, "folderModeLibrary")
    qtbot.wait(60)
    assert text_of(screen, "setupFooterText") == "Finish works once the three needed steps are done"
    assert child(screen, QPushButton, "setupFinish").property("ready") == "false"
    press(screen, "setupFinish")
    assert text_of(screen, "setupFooterText").startswith("Still to do:") and steps.called("finish") == []
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Ready. The rest can wait."


def test_heads_are_buttons_named_with_their_state(qtbot, make, steps, world, line):
    steps.rows_found = False
    screen = folder_mode(qtbot, make, steps, world, marks=("mode", "phone-later"))
    names = {"engine": "Speech engine", "folder": "Transcripts folder", "programs": "Programs", "test": "Try one link",
             "phone": "Phone inbox", "shortcut": "Shortcut"}
    states = {"engine": "to do", "folder": "to do", "programs": "to do", "test": "optional but recommended", "phone": "later",
              "shortcut": "optional"}
    for key in KEYS:
        button = head(screen, key)
        assert isinstance(button, QPushButton) and button.accessibleName() == f"{names[key]}, {states[key]}", key
        assert button.accessibleDescription() == ("Open" if key == "engine" else "Closed"), key
    click_head(screen, "phone")
    assert head(screen, "phone").accessibleDescription() == "Open" and head(screen, "engine").accessibleDescription() == "Closed"
    world.engine = True
    screen.refresh_checks()
    settled(qtbot, screen)
    assert head(screen, "engine").accessibleName() == "Speech engine, done"


def test_enter_and_space_open_and_close_a_step(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
        qtbot.keyClick(head(screen, "programs"), key)  # a push button outside a dialog ignores Enter: the head handles it
        assert open_keys(screen) == ["programs"], key
        qtbot.keyClick(head(screen, "programs"), key)
        assert open_keys(screen) == [], key


def test_the_row_outline_shows_for_the_keyboard_only(qtbot, make, steps, world, line):
    """Ariel's re-check (2026-12-02): the amber outline on the row focused when the window opens, and on a clicked row,
    read as a stray highlight. It shows only once the person moves by keyboard."""
    from transcript_shelf import focusring

    screen = folder_mode(qtbot, make, steps, world)
    screen.activateWindow()
    qtbot.waitUntil(screen.isActiveWindow, timeout=3000)
    focusring.watcher().reset()  # as the app just opened: nothing pressed yet
    head(screen, "engine").setFocus(Qt.FocusReason.OtherFocusReason)

    def ringed(key):
        return head(screen, key).hasFocus() and head(screen, key).property(focusring.PROPERTY) is True

    assert head(screen, "engine").hasFocus() and not ringed("engine")
    QTest.mouseClick(head(screen, "programs"), Qt.MouseButton.LeftButton)
    assert head(screen, "programs").hasFocus() and not ringed("programs")
    QTest.keyClick(head(screen, "programs"), Qt.Key.Key_Tab)
    focused = screen.focusWidget()
    assert focused.property(focusring.PROPERTY) is True and focused.hasFocus()


def test_focus_inside_a_folded_step_goes_to_the_next_open_head(qtbot, make, steps, world, line):
    screen = folder_mode(qtbot, make, steps, world)
    press(screen, "engineStart")
    child(screen, QPushButton, "engineCarry").setFocus()
    assert screen.focusWidget() is child(screen, QPushButton, "engineCarry")
    world.engine = True
    steps.engines[-1].finish(ENGINE_OK)  # the engine finishes: it folds, the folder opens
    qtbot.waitUntil(lambda: open_keys(screen) == ["folder"], timeout=3000)
    assert screen.focusWidget() is head(screen, "folder")
    # a row the person opens keeps focus on its own head
    head(screen, "programs").setFocus()
    click_head(screen, "programs")
    assert screen.focusWidget() is head(screen, "programs")
    # nothing opens: focus goes to the folded step's own head
    steps.add_mark(line, "test")
    world.folder = True
    click_head(screen, "folder")
    child(screen, QPushButton, "folderUse").setFocus()
    press(screen, "folderUse")
    qtbot.waitUntil(lambda: open_keys(screen) == [] and ring_kind(screen, "folder") == "done", timeout=3000)
    assert screen.focusWidget() is head(screen, "folder")


def test_tab_order_follows_the_rows_after_programs_rebuilds(qtbot, make, steps, world):
    steps.rows_found = False
    steps.git_found = False
    screen = folder_mode(qtbot, make, steps, world, mode="library")
    screen.select("programs")
    steps.ytdlp_found = False  # a different set of rows: they are rebuilt by the next look
    screen.refresh_checks()
    settled(qtbot, screen)

    def chain() -> list[str]:
        order, widget = [], head(screen, "engine")
        while True:
            if widget.isVisibleTo(screen) and widget.focusPolicy() & Qt.FocusPolicy.TabFocus:
                order.append(widget.objectName())
            widget = widget.nextInFocusChain()
            if widget is head(screen, "engine"):
                return order

    order = chain()
    heads = [f"stepHead{key.capitalize()}" for key in KEYS]
    shown = [name for name in order if name in heads]
    assert shown == ["stepHeadEngine", "stepHeadFolder", "stepHeadPrograms", "stepHeadTest", "stepHeadPhone",
                     "stepHeadShortcut"]
    inside = order[order.index("stepHeadPrograms") + 1: order.index("stepHeadTest")]
    assert "programCopy0" in inside and "programsCheck" in inside and "ytdlpGet" in inside, order  # right after its head


def test_the_narrow_window_has_one_column_and_no_indent(qtbot, make, steps, world):
    wide = folder_mode(qtbot, make, steps, world, width=1400)
    wide.select("programs")
    qtbot.wait(40)
    assert head(wide, "engine").width() == 640 and head(wide, "programs").width() == 640  # at most 640, centred
    assert body(wide, "programs").geometry().x() == 34  # the content lines up with the name
    assert abs(head(wide, "engine").mapTo(wide, QPoint(0, 0)).x() * 2 + 640 - wide.width()) <= 24  # centred (the bar's width)
    narrow = folder_mode(qtbot, make, steps, world, width=520, marks=())
    narrow.select("programs")
    qtbot.wait(40)
    xs = {head(narrow, key).mapTo(narrow, QPoint(0, 0)).x() for key in KEYS}
    assert len(xs) == 1 and 16 <= xs.pop() <= 20  # one column, the list's 16 px sides
    assert head(narrow, "engine").width() >= 520 - 16 * 2 - 16  # it fills the width
    assert body(narrow, "programs").geometry().x() == 0  # no indent
    assert child(narrow, QLabel, "setupCount").mapTo(narrow, QPoint(0, 0)).y() > child(narrow, QLabel, "setupHeading").mapTo(
        narrow, QPoint(0, 0)).y()  # the count moves under the heading
    assert child(wide, QLabel, "setupCount").mapTo(wide, QPoint(0, 0)).y() < child(wide, QLabel, "setupHeading").mapTo(
        wide, QPoint(0, 0)).y() + child(wide, QLabel, "setupHeading").height()  # and beside it when there is room


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_the_rings_meet_3_to_1_in_both_themes(qapp, mode):
    t = theme.TOKENS[mode]
    kinds = ("todo", "working", "done", "problem")
    ratios = {kind: round(contrast(setup_screen.ring_colour(kind, mode), t["win"]), 2) for kind in kinds}
    assert len(ratios) == 4 and all(value >= 3 for value in ratios.values()), ratios
    assert setup_screen.ring_colour("working", mode) == (t["accent"] if mode == "dark" else t["accentText"])
    assert setup_screen.ring_colour("todo", mode) == t["muted"] and setup_screen.ring_colour("problem", mode) == t["danger"]
    assert contrast(t["win"], setup_screen.ring_colour("done", mode)) >= 3  # the check mark in the window colour on the fill
    theme.apply(qapp, mode)  # what is drawn differs by state: not the colour alone, not a spoken name alone
    pictures = []
    for kind in kinds:
        ring = setup_screen._Ring()
        ring.set_kind(kind)
        pictures.append(ring.grab().toImage())
    assert all(pictures[a] != pictures[b] for a in range(4) for b in range(a + 1, 4))


def test_the_first_open_plays_once_at_start_while_setup_is_not_done_and_not_again_that_run(qtbot, make, steps, monkeypatch):
    monkeypatch.setattr(motion, "reduced", lambda: False)
    screen = make("", first_open=True)
    parts = screen.findChildren(motion.Rise)
    assert len(parts) >= 10  # the heading row, the count, six rows, the group label, the footer
    assert screen._animator.active() > 0 and all(part.graphicsEffect() is not None for part in parts)  # it plays
    qtbot.waitUntil(lambda: screen._animator.active() == 0, timeout=5000)
    assert all(part.graphicsEffect() is None for part in parts)  # and ends: every effect is removed
    assert all(child(screen, QWidget, f"stepBody{key.capitalize()}").graphicsEffect() is None for key in KEYS)
    screen.hide()  # back from the phone page: the same screen is shown again
    screen.show()
    qtbot.wait(100)
    assert screen._animator.active() == 0 and all(part.graphicsEffect() is None for part in parts)
    plain = make("KEEP_AS=folder\n", marks=("mode",))  # no first_open: nothing plays
    assert all(part.graphicsEffect() is None for part in plain.findChildren(motion.Rise))


def test_a_row_that_opens_during_the_first_open_gets_no_reveal_of_its_own(qtbot, make, steps, world, monkeypatch):
    monkeypatch.setattr(motion, "reduced", lambda: False)
    screen = make("KEEP_AS=folder\n", marks=("mode",), first_open=True)
    qtbot.waitUntil(lambda: open_keys(screen) == ["engine"], timeout=3000)
    assert screen._animator.active() > 0  # the intro is still running
    assert body(screen, "engine").graphicsEffect() is None  # no opacity effect nested inside the row's own
    assert body(screen, "engine").maximumHeight() == motion.QWIDGETSIZE_MAX
    qtbot.waitUntil(lambda: screen._animator.active() == 0, timeout=5000)
    click_head(screen, "programs")  # later too, a row opens at once (Task 21d)
    assert body(screen, "programs").isVisible() and body(screen, "programs").graphicsEffect() is None
    assert body(screen, "programs").maximumHeight() == motion.QWIDGETSIZE_MAX and not body(screen, "engine").isVisible()


def test_a_working_ring_turns_and_a_still_one_stands_still_when_motion_is_off(qtbot, make, steps, world, monkeypatch):
    screen = folder_mode(qtbot, make, steps, world)  # motion off (the suite's default)
    press(screen, "engineStart")
    tick = child(screen, QWidget, "stepTickEngine")
    first = tick.grab().toImage()
    qtbot.wait(250)
    assert tick.kind == "working" and tick.grab().toImage() == first and not screen._spinner.active()  # a still ring with a gap
    monkeypatch.setattr(motion, "reduced", lambda: False)
    moving = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, moving)
    press(moving, "engineStart")
    qtbot.waitUntil(lambda: moving._spinner.active(), timeout=2000)
    before = child(moving, QWidget, "stepTickEngine").grab().toImage()
    qtbot.waitUntil(lambda: child(moving, QWidget, "stepTickEngine").grab().toImage() != before, timeout=2000)
    moving.hide()  # a hidden window: the ring's timer stops
    assert not moving._spinner.active()


def test_rows_open_and_fold_at_once_even_with_motion_on(qtbot, make, steps, world, line, monkeypatch):
    """Ariel's re-check (2026-12-02): growing rows felt laggy and uneven on a 165 Hz screen (Qt steps an animation on its own
    clock, not the screen's); a shorter shared timing still felt uneven; rows with Windows' animations off felt better. Rows
    now open and fold at once for everyone; the small motions (the first open, a tick's pop, the track) stay."""
    monkeypatch.setattr(motion, "reduced", lambda: False)  # Windows' animation effects on
    steps.rows_found = False
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    qtbot.waitUntil(lambda: screen._animator.active() == 0, timeout=3000)
    assert open_keys(screen) == ["engine"]
    click_head(screen, "programs")
    assert screen._animator.active() == 0  # nothing started: no grow, no fold
    assert open_keys(screen) == ["programs"] and not body(screen, "engine").isVisible()
    for key in ("programs", "engine"):
        assert body(screen, key).graphicsEffect() is None and body(screen, key).maximumHeight() == motion.QWIDGETSIZE_MAX
    click_head(screen, "folder")
    assert screen._animator.active() == 0 and open_keys(screen) == ["folder"]
    world.engine = True  # a step that finishes still pops its tick: the small motions stay
    screen.refresh_checks()
    qtbot.waitUntil(lambda: screen._animator.active() > 0, timeout=3000)
    assert ring_kind(screen, "engine") == "done"
    screen._animator.finish_all()


# ---- Task 16c, the fix round (review findings) ---------------------------------------------------------------------------------

def hold_prepare_folder(steps) -> threading.Event:
    """The folder job waits until the returned event is set (it runs on the background thread)."""
    gate = threading.Event()
    real = steps.prepare_folder

    def slow(home, settings, folder, mode, *, identity=None, git=None):
        gate.wait(5)
        return real(home, settings, folder, mode, identity=identity, git=git)

    steps.prepare_folder = slow
    return gate


def test_a_restart_with_a_test_link_never_saves_the_default_mode(qtbot, make, steps, world, line, env, home):
    line.meta_set(FakeSteps.TEST_ITEM_KEY, "1")  # a test link was run against this (unmarked) library, and setup restarted
    screen = make("KEEP_AS=library\n")
    settled(qtbot, screen)
    assert steps.called("save_values") == [] and env.saved == [] and steps.marks(line) == set()
    assert "KEEP_AS=library" in (home / "settings.env").read_text(encoding="utf-8")
    screen.select("folder")
    assert child(screen, QWidget, "folderModeText").isVisible() and not child(screen, QPushButton, "folderModeFolder").isVisible()
    assert steps.called("program_rows")[0] == ("program_rows", "library")  # the filing goes on in the mode it began in


def test_finish_and_try_one_link_wait_for_a_retried_engine_and_a_replaced_folder(qtbot, make, steps, world, line):
    screen = folder_mode(qtbot, make, steps, world)
    press(screen, "engineStart")
    world.engine = world.folder = True  # the engine's files pass inspection, but the test clip fails
    steps.engines[-1].finish(StepResult(False, "The engine ran but the test clip did not come out right. Run the setup again.",
                                        offer_processor=True))
    qtbot.waitUntil(lambda: state_word(screen, "engine") == "needs you", timeout=3000)
    settled(qtbot, screen)
    press(screen, "engineProcessor")  # the retry runs
    assert state_word(screen, "engine") == "working"
    press(screen, "setupFinish")
    assert text_of(screen, "setupFooterText") == "Still to do: Speech engine." and steps.called("finish") == []
    # (Try one link while the retry runs is test_the_retry_test_shows_the_engine_message_and_enqueues_nothing)
    steps.hold_rows = threading.Event()  # it succeeds, and its confirming check is out
    steps.engines[-1].finish(ENGINE_OK)
    qtbot.waitUntil(lambda: summary(screen, "engine") == "Checking with a test clip", timeout=3000)
    press(screen, "setupFinish")
    assert "Speech engine" in text_of(screen, "setupFooterText") and steps.called("finish") == []
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Ready. The rest can wait."
    # a folder that is already valid and is replaced: it is not accepted while the job runs
    screen.select("folder")
    gate = hold_prepare_folder(steps)
    press(screen, "folderUse")
    press(screen, "setupFinish")
    assert text_of(screen, "setupFooterText") == "Still to do: Transcripts folder." and steps.called("finish") == []
    gate.set()
    settled(qtbot, screen)
    press(screen, "setupFinish")
    assert steps.called("finish") == [("finish",)]


def test_the_mode_cannot_change_while_the_folder_job_runs(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    screen.select("folder")
    gate = hold_prepare_folder(steps)
    press(screen, "folderUse")
    assert not child(screen, QPushButton, "folderModeFolder").isEnabled()
    assert not child(screen, QPushButton, "folderModeLibrary").isEnabled()
    saves = len(steps.called("save_values"))
    screen._pick_mode("library")  # not by a call either
    assert len(steps.called("save_values")) == saves and screen._mode() == "folder"
    gate.set()
    settled(qtbot, screen)
    assert child(screen, QPushButton, "folderModeLibrary").isEnabled() and child(screen, QPushButton, "folderModeFolder").isChecked()
    assert steps.called("prepare_folder")[-1][2] == "folder"


def test_a_failed_check_for_the_previous_mode_changes_nothing(qtbot, make, steps, world):
    world.engine = world.folder = True
    screen = folder_mode(qtbot, make, steps, world)
    assert text_of(screen, "setupCount") == "3 of 3 needed steps done"
    gate_first, gate_second, calls = threading.Event(), threading.Event(), []
    real = steps.program_rows

    def flaky(settings, keep_as, which=None):
        calls.append(keep_as)
        if len(calls) == 1:  # the check that is out when the mode changes: it breaks
            gate_first.wait(5)
            raise OSError("a check that broke")
        gate_second.wait(5)
        return real(settings, keep_as)

    steps.program_rows = flaky
    screen.refresh_checks()
    qtbot.waitUntil(lambda: len(calls) == 1, timeout=3000)
    screen.select("folder")
    press(screen, "folderModeLibrary")  # the mode changes while that check is out
    gate_first.set()
    qtbot.waitUntil(lambda: len(calls) == 2, timeout=3000)  # the superseded failure is dropped and the new check asked
    qtbot.wait(60)
    assert text_of(screen, "setupCount") == "3 of 3 needed steps done" and summary(screen, "programs") == "All found"
    assert screen._stale and screen._display is not None and calls == ["folder", "library"]
    gate_second.set()
    settled(qtbot, screen)
    assert not screen._stale and text_of(screen, "setupCount") == "3 of 3 needed steps done"


def test_the_rows_and_the_count_hold_still_until_the_new_check_and_the_old_messages_go(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    screen.select("folder")
    steps.folder_results = [StepResult(False, "That folder is inside Transcript Shelf's own files. Pick another folder.")]
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert summary(screen, "folder") == "Needs you" and ring_kind(screen, "folder") == "problem"
    screen._begin_engine("gpu")
    steps.engines[-1].push(SetupStep("download", "model.bin", 430, 1000), "downloading model.bin")
    qtbot.waitUntil(lambda: summary(screen, "engine") == "Downloading · 43%", timeout=3000)
    count = text_of(screen, "setupCount")
    steps.hold_rows = threading.Event()  # the new mode's check is out
    press(screen, "folderModeLibrary")
    steps.engines[-1].push(SetupStep("download", "model.bin", 800, 1000), "downloading model.bin")
    qtbot.wait(120)
    assert summary(screen, "folder") == "Needs you" and ring_kind(screen, "folder") == "problem"  # not "Pick where notes go"
    assert summary(screen, "engine") == "Downloading · 43%"  # the percentage holds too
    assert text_of(screen, "setupCount") == count
    assert "own files" in text_of(screen, "folderResult")  # its message goes with the new check, not before
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert summary(screen, "folder") == "Pick where notes go" and summary(screen, "engine") == "Downloading · 80%"
    assert text_of(screen, "folderResult") == "" and not child(screen, QLabel, "folderResult").isVisible()


def test_closing_a_row_and_opening_it_again_at_once_leaves_its_controls_showing(qtbot, make, steps, world, monkeypatch):
    monkeypatch.setattr(motion, "reduced", lambda: False)
    screen = folder_mode(qtbot, make, steps, world)
    qtbot.waitUntil(lambda: open_keys(screen) == ["engine"] and screen._animator.active() == 0, timeout=3000)
    click_head(screen, "engine")  # it folds (at once: Task 21d) ...
    assert open_keys(screen) == [] and screen._animator.active() == 0
    click_head(screen, "engine")  # ... and is opened again straight after
    assert open_keys(screen) == ["engine"] and head(screen, "engine").accessibleDescription() == "Open"
    assert child(screen, QPushButton, "engineStart").isVisible() and body(screen, "engine").maximumHeight() == motion.QWIDGETSIZE_MAX


def test_download_stays_off_while_a_finished_download_waits_for_its_check(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    press(screen, "engineStart")
    steps.hold_rows = threading.Event()  # the check that confirms the download is out
    world.engine = True
    steps.engines[-1].finish(ENGINE_OK)
    qtbot.waitUntil(lambda: summary(screen, "engine") == "Checking with a test clip", timeout=3000)
    assert not child(screen, QPushButton, "engineStart").isVisible()
    starts = len(steps.called("start_engine"))
    screen._begin_engine("gpu")  # not by a call either
    assert len(steps.called("start_engine")) == starts
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert state_word(screen, "engine") == "done" and len(steps.called("start_engine")) == starts


def test_a_new_test_link_is_not_masked_by_an_earlier_success(qtbot, make, steps, world, line):
    world.engine = world.folder = True
    screen = folder_mode(qtbot, make, steps, world, marks=("mode", "test"))
    assert summary(screen, "test") == "Worked"
    screen.select("test")
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    qtbot.waitUntil(lambda: summary(screen, "test") == "Working on it", timeout=3000)
    item = worker_takes(line)
    line.fail(item.id, "download", "Could not download that video. It may be private or removed.")
    qtbot.waitUntil(lambda: summary(screen, "test") == "Didn't work", timeout=3000)
    assert state_word(screen, "test") == "needs you" and not filed_box_shown(screen)  # the mark is only the fallback


def test_the_mode_mark_is_written_only_from_a_readable_file_and_an_editable_setup(qtbot, make, steps, world, line):
    broken = make("NOT_A_NAME=1\n")  # the settings file cannot be read: the screen falls back to a mode it has no basis to save
    settled(qtbot, broken)
    broken.select("folder")
    press(broken, "folderModeLibrary")  # the fallback mode, already selected
    press(broken, "folderUse")
    settled(qtbot, broken)
    assert steps.marks(line) == set() and steps.called("save_values") == [] and steps.called("prepare_folder") == []
    reopened = make("KEEP_AS=folder\n", read_only=True)  # a legacy install reopened from Settings: no mode mark, and none to add
    settled(qtbot, reopened)
    reopened.select("folder")
    press(reopened, "folderUse")
    settled(qtbot, reopened)
    assert steps.marks(line) == set() and steps.called("save_values") == []


def test_the_reopened_screen_applies_its_first_result_without_motion(qtbot, make, steps, world, monkeypatch):
    monkeypatch.setattr(motion, "reduced", lambda: False)  # motion on
    steps.hold_rows = threading.Event()
    screen = make("KEEP_AS=folder\n", read_only=True, marks=("mode",))
    qtbot.wait(60)
    track = child(screen, QWidget, "setupCountTrack")
    steps.hold_rows.set()
    qtbot.waitUntil(lambda: open_keys(screen) != [], timeout=3000)  # the first result opened the first unfinished step ...
    assert screen._animator.active() == 0 and body(screen, open_keys(screen)[0]).graphicsEffect() is None  # ... with no reveal
    assert track.fraction() > 0 and track.shown() == track.fraction()  # and the count did not slide
    click_head(screen, "programs")  # a row opens at once there too (Task 21d)
    assert open_keys(screen) == ["programs"] and screen._animator.active() == 0


def test_an_open_head_shows_no_summary_beside_its_name(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    engine, programs = child(screen, QLabel, "stepSummaryEngine"), child(screen, QLabel, "stepSummaryPrograms")
    assert not engine.isVisibleTo(head(screen, "engine")) and programs.isVisibleTo(head(screen, "programs"))
    click_head(screen, "programs")
    assert engine.isVisibleTo(head(screen, "engine")) and not programs.isVisibleTo(head(screen, "programs"))
    assert programs.text() == "All found" and "All found" in html.unescape(head(screen, "programs").toolTip())  # the words are kept
    click_head(screen, "programs")  # none open: every summary shows
    assert engine.isVisibleTo(head(screen, "engine")) and programs.isVisibleTo(head(screen, "programs"))


def test_no_head_opens_before_the_first_check_however_it_is_asked(qtbot, make, steps, world):
    steps.hold_rows = threading.Event()
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    qtbot.wait(60)
    screen.select("programs")
    assert open_keys(screen) == [] and not screen._person
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert open_keys(screen) == ["engine"]  # the rule for the first result was not bypassed


def test_download_pressed_from_the_keyboard_hands_focus_to_carry_on(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    child(screen, QPushButton, "engineStart").setFocus()
    qtbot.keyClick(child(screen, QPushButton, "engineStart"), Qt.Key.Key_Space)
    assert steps.called("start_engine") and child(screen, QPushButton, "engineCarry").isVisible()
    assert screen.focusWidget() is child(screen, QPushButton, "engineCarry")


def test_try_one_link_says_it_opens_once_the_engine_is_ready(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)  # the engine is not set up
    screen.select("test")
    assert text_of(screen, "testLocked") == "Opens once the speech engine is ready." and child(screen, QWidget, "testLocked").isVisible()
    assert not child(screen, QLineEdit, "testEdit").isVisible() and not child(screen, QPushButton, "testRun").isVisible()
    world.engine = True
    screen.refresh_checks()
    settled(qtbot, screen)
    assert not child(screen, QWidget, "testLocked").isVisible() and child(screen, QLineEdit, "testEdit").isVisible()


def test_a_folder_summary_has_one_separator_below_a_drive_or_share_root():
    tail = setup_screen._path_tail
    assert tail("C:\\Notes") == "C:\\Notes" and tail("C:\\") == "C:\\"
    assert tail("C:\\Users\\made-up\\Documents\\Transcripts") == "Documents\\Transcripts"
    assert tail("\\\\server\\share\\Notes") == "\\\\server\\share\\Notes"
    assert tail("\\\\server\\share\\a\\Notes") == "a\\Notes"


# ---- Task 16d: the timing cases Task 16c's review left (an older check, a refused folder, a removed link, a repaired file) ------

class HeldChecks:
    """From now on every check begins and then waits at a gate of its own, in the order they begin: ``gates[n]`` is the n-th.
    ``release(n)`` lets the n-th go (once it has begun); ``release_all`` lets this one and every later one go."""

    def __init__(self, qtbot, steps) -> None:
        self.qtbot, self.gates, self.free, self._real = qtbot, [], False, steps.program_rows
        steps.program_rows = self._rows

    def _rows(self, settings, keep_as, which=None):
        gate = threading.Event()
        self.gates.append(gate)
        if not self.free:
            gate.wait(10)
        return self._real(settings, keep_as)

    def began(self, count: int) -> None:
        self.qtbot.waitUntil(lambda: len(self.gates) >= count, timeout=3000)

    def release(self, number: int) -> None:
        self.began(number + 1)
        self.gates[number].set()

    def release_all(self) -> None:
        self.free = True
        for gate in self.gates:
            gate.set()


@pytest.mark.parametrize("old_check_says", [True, False], ids=["old-check-says-it-is-there", "old-check-says-it-is-not"])
def test_an_older_check_cannot_release_the_engines_confirmation(qtbot, make, steps, world, env, old_check_says):
    world.folder = True
    screen = folder_mode(qtbot, make, steps, world)  # the folder passes; the engine is not set up
    press(screen, "engineStart")
    held = HeldChecks(qtbot, steps)
    screen.refresh_checks()  # a check begins ...
    held.began(1)
    world.engine = old_check_says  # (what that check will find: the files before, or the files being replaced)
    steps.engines[-1].finish(ENGINE_OK)  # ... and the engine setup finishes while it is out
    qtbot.waitUntil(lambda: summary(screen, "engine") == "Checking with a test clip", timeout=3000)
    held.release(0)  # the older check comes back first
    held.began(2)  # the check asked after the engine run is out now (and held): the older one has been read
    assert state_word(screen, "engine") == "working"
    assert not child(screen, QPushButton, "engineStart").isVisible()  # no second download is offered
    starts = len(steps.called("start_engine"))
    screen._begin_engine("gpu")  # not by a call either
    assert len(steps.called("start_engine")) == starts
    press(screen, "setupFinish")
    assert steps.called("finish") == [] and "Speech engine" in text_of(screen, "setupFooterText")
    screen.select("test")  # Try one link: the step says the engine is not ready, and the guard behind it refuses as well
    assert child(screen, QWidget, "testLocked").isVisible() and not child(screen, QLineEdit, "testEdit").isVisible()
    child(screen, QLineEdit, "testEdit").setText(LINK)
    screen._try_link()
    assert text_of(screen, "testMessage") == "Finish Speech engine first." and env.links == []
    world.engine = True
    held.release(1)  # the first check asked after the engine run returns: now it counts
    settled(qtbot, screen)
    assert state_word(screen, "engine") == "done" and text_of(screen, "setupFooterText") == "Ready. The rest can wait."
    assert child(screen, QLineEdit, "testEdit").isVisible() and len(steps.called("start_engine")) == starts
    press(screen, "setupFinish")
    assert steps.called("finish") == [("finish",)]


def test_an_older_check_cannot_release_the_folders_confirmation(qtbot, make, steps, world):
    world.engine = world.folder = True
    screen = folder_mode(qtbot, make, steps, world)
    screen.select("folder")
    held = HeldChecks(qtbot, steps)
    gate = hold_prepare_folder(steps)
    press(screen, "folderUse")  # the folder is made again ...
    screen.refresh_checks()  # ... a check is asked meanwhile (it waits behind the job on the one background thread) ...
    gate.set()  # ... and the job ends while that check is out
    held.began(1)
    qtbot.waitUntil(lambda: text_of(screen, "folderResult") == "Folder ready.", timeout=3000)
    held.release(0)  # the check that began before the job ended comes back first
    held.began(2)
    assert state_word(screen, "folder") == "working"
    press(screen, "setupFinish")
    assert steps.called("finish") == [] and text_of(screen, "setupFooterText") == "Still to do: Transcripts folder."
    held.release(1)
    settled(qtbot, screen)
    assert state_word(screen, "folder") == "done"
    press(screen, "setupFinish")
    assert steps.called("finish") == [("finish",)]


def test_a_failed_folder_replacement_keeps_finish_held_until_a_folder_passes(qtbot, make, steps, world, env, tmp_path):
    world.engine = world.folder = True
    screen = folder_mode(qtbot, make, steps, world)  # the saved folder is valid and passed
    assert text_of(screen, "setupFooterText") == "Ready. The rest can wait."
    screen.select("folder")
    edit = child(screen, QLineEdit, "folderEdit")
    saved = edit.text()
    refused = "That folder is inside Transcript Shelf's own files. Pick another folder."
    env.picked = str(tmp_path / "another-one")  # a different path ...
    press(screen, "folderChoose")
    assert edit.text() != saved
    steps.folder_results = [StepResult(False, refused)]  # ... that the job refuses
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert text_of(screen, "folderResult") == refused and edit.text() != saved
    assert state_word(screen, "folder") == "needs you" and text_of(screen, "setupCount") == "2 of 3 needed steps done"
    press(screen, "setupFinish")  # the earlier folder's passing check does not count for the folder the field shows
    assert steps.called("finish") == [] and text_of(screen, "setupFooterText") == "Still to do: Transcripts folder."
    screen.select("test")
    child(screen, QLineEdit, "testEdit").setText(LINK)
    screen._try_link()
    assert text_of(screen, "testMessage") == "Finish Transcripts folder first." and env.links == []
    # a folder that passes for the path shown releases it
    screen.select("folder")
    steps.folder_results = [StepResult(True, "Folder ready.")]
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert state_word(screen, "folder") == "done" and text_of(screen, "setupFooterText") == "Ready. The rest can wait."
    # refused once more: the field going back to the saved folder releases it too, and Finish is allowed
    env.picked = str(tmp_path / "and-another")
    press(screen, "folderChoose")
    steps.folder_results = [StepResult(False, refused)]
    press(screen, "folderUse")
    settled(qtbot, screen)
    press(screen, "setupFinish")
    assert steps.called("finish") == []
    env.picked = saved
    press(screen, "folderChoose")
    qtbot.waitUntil(lambda: text_of(screen, "setupFooterText") == "Ready. The rest can wait.", timeout=3000)
    press(screen, "setupFinish")
    assert steps.called("finish") == [("finish",)]


def test_a_removed_second_test_link_does_not_say_worked(qtbot, make, steps, world, line):
    world.engine = world.folder = True
    screen = folder_mode(qtbot, make, steps, world, marks=("mode", "test"))  # a first link was filed in an earlier window
    assert summary(screen, "test") == "Worked"
    screen.select("test")
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    assert summary(screen, "test") == "Working on it"
    line.remove(line.snapshot().waiting[0].id)  # the second link is taken off the board by hand
    qtbot.waitUntil(lambda: summary(screen, "test") != "Working on it", timeout=3000)
    qtbot.wait(100)
    assert text_of(screen, "testMessage") == "The test link left the line without being filed. Try it again."
    assert summary(screen, "test") != "Worked" and state_word(screen, "test") != "done" and not filed_box_shown(screen)
    assert open_keys(screen) == ["test"]  # the row did not fold
    # an unrelated written post (no filing id) files afterwards: it is never taken for the removed link's note
    line.add("https://x.com/made-up/status/1", "")
    other = line.next()
    line.done(other.id, filed_note(None, title="Someone else's post", platform="x", rel="x/other.md", at=time.time() + 1))
    qtbot.wait(150)
    assert text_of(screen, "testMessage") == "The test link left the line without being filed. Try it again."
    assert summary(screen, "test") != "Worked" and not filed_box_shown(screen) and open_keys(screen) == ["test"]
    assert not child(screen, QPushButton, "testOpen").isVisible()


@pytest.mark.parametrize("asked", ["message", "identity"])
def test_a_new_modes_folder_message_and_identity_fields_survive_the_follow_up_check(qtbot, make, steps, world, asked):
    screen = folder_mode(qtbot, make, steps, world)
    screen.select("folder")
    held = HeldChecks(qtbot, steps)
    screen.refresh_checks()
    held.began(1)
    press(screen, "folderModeLibrary")  # the mode changes while a check is out: that one will be dropped, the new mode's asked
    words = "That folder is inside Transcript Shelf's own files. Pick another folder."
    steps.folder_results = [StepResult(False, "Git needs your name and email.", needs_identity=True) if asked == "identity"
                            else StepResult(False, words)]
    press(screen, "folderUse")  # the new mode's folder job is queued behind that check ...
    held.release(0)
    held.began(2)  # ... so it answers before the new mode's check (asked once the old one landed, behind the job) does
    if asked == "identity":
        qtbot.waitUntil(lambda: child(screen, QWidget, "folderIdentityName").isVisible(), timeout=3000)
    else:
        qtbot.waitUntil(lambda: text_of(screen, "folderResult") == words, timeout=3000)
    held.release(1)  # the check that follows the mode change lands
    held.began(3)
    held.release_all()
    settled(qtbot, screen)
    assert steps.called("prepare_folder")[-1][2] == "library"
    if asked == "identity":
        assert child(screen, QWidget, "folderIdentityName").isVisible() and child(screen, QWidget, "folderIdentityEmail").isVisible()
    else:
        assert text_of(screen, "folderResult") == words and child(screen, QLabel, "folderResult").isVisible()


def test_a_repaired_settings_file_is_reconciled_before_its_checks_count(qtbot, make, steps, world, home):
    broken = make("NOT_A_NAME=1\n")  # the file cannot be read: the screen shows the mode it falls back to
    settled(qtbot, broken)
    assert child(broken, QPushButton, "folderModeLibrary").isChecked()
    write_settings(home, "KEEP_AS=folder\n")  # repaired while setup is open
    press(broken, "programsCheck")  # Check again
    settled(qtbot, broken)
    assert steps.called("program_rows")[-1] == ("program_rows", "folder")  # the check ran in the file's mode ...
    assert child(broken, QPushButton, "folderModeFolder").isChecked() and not child(broken, QPushButton, "folderModeLibrary").isChecked()
    assert steps.called("save_values") == [] and steps.marks(broken._line) == set()  # ... and the screen changed to it, saving nothing
    # repaired, and the shown choice pressed before any check: it is compared with the file as it is read now
    write_settings(home, "NOT_A_NAME=1\n")
    again = make(None)
    settled(qtbot, again)
    again.select("folder")
    write_settings(home, "KEEP_AS=folder\n")
    steps.calls.clear()
    order: list[str] = []
    real_save, real_mark = steps.save_values, steps.add_mark

    def save(home_, changes):
        order.append("save")
        return real_save(home_, changes)

    def mark(line_, name):
        order.append("mark")
        real_mark(line_, name)

    steps.save_values, steps.add_mark = save, mark
    press(again, "folderModeLibrary")  # the choice that is shown: the file says folder
    assert steps.called("save_values") == [("save_values", {"KEEP_AS": "library"})] and order == ["save", "mark"]
    assert "KEEP_AS=library" in (home / "settings.env").read_text(encoding="utf-8")
    settled(qtbot, again)
    assert child(again, QPushButton, "folderModeLibrary").isChecked() and steps.called("program_rows")[-1] == ("program_rows", "library")


def test_the_original_filing_test_reopens_the_row_before_open_note(qtbot, make, steps, world, env, line):
    screen = three_done(qtbot, make, steps, world)
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    item = worker_takes(line)
    line.done(item.id, filed_note(item.id))
    qtbot.waitUntil(lambda: filed_box_shown(screen), timeout=3000)
    qtbot.waitUntil(lambda: "test" not in open_keys(screen), timeout=3000)  # the step folds once its link is filed
    assert not child(screen, QPushButton, "testOpen").isVisible()  # a person cannot press it now
    click_head(screen, "test")  # so the person opens the row again, and Open note is there to be pressed
    assert open_keys(screen) == ["test"] and child(screen, QPushButton, "testOpen").isVisible()
    child(screen, QPushButton, "testOpen").click()
    assert env.notes == [("tiktok/2026-11-27-a.md", None)]  # with the folder it was filed in (None: not recorded)


def test_the_retry_test_shows_the_engine_message_and_enqueues_nothing(qtbot, make, steps, world, env, line):
    screen = folder_mode(qtbot, make, steps, world)
    press(screen, "engineStart")
    world.engine = world.folder = True
    steps.engines[-1].finish(StepResult(False, "The engine ran but the test clip did not come out right. Run the setup again.",
                                        offer_processor=True))
    qtbot.waitUntil(lambda: state_word(screen, "engine") == "needs you", timeout=3000)
    settled(qtbot, screen)
    press(screen, "engineProcessor")  # the retry runs
    assert state_word(screen, "engine") == "working"
    screen.select("test")
    # what a person sees: the step says it opens once the engine is ready, and there is no link form to use
    assert text_of(screen, "testLocked") == "Opens once the speech engine is ready." and child(screen, QWidget, "testLocked").isVisible()
    assert not child(screen, QLineEdit, "testEdit").isVisible() and not child(screen, QPushButton, "testRun").isVisible()
    assert env.links == [] and env.rechecks == 0 and line.snapshot().waiting == []
    # and the guard behind it, called directly (no person can reach the form), adds nothing either
    child(screen, QLineEdit, "testEdit").setText(LINK)
    screen._try_link()
    assert text_of(screen, "testMessage") == "Finish Speech engine first."
    assert env.links == [] and env.rechecks == 0 and line.snapshot().waiting == []


# ---- Task 16d, the fix round (review findings 4 to 9) ---------------------------------------------------------------------------

def test_a_locally_rejected_folder_replacement_keeps_finish_and_try_one_link_held(qtbot, make, steps, world, env):
    world.engine = world.folder = True
    screen = folder_mode(qtbot, make, steps, world)  # the saved folder is valid and passed
    assert text_of(screen, "setupFooterText") == "Ready. The rest can wait."
    screen.select("folder")
    edit = child(screen, QLineEdit, "folderEdit")
    saved = edit.text()
    edit.selectAll()
    qtbot.keyClick(edit, Qt.Key.Key_Delete)  # the person clears the field
    press(screen, "folderUse")
    assert text_of(screen, "folderResult") == "Type or choose a folder first." and edit.text() == ""
    assert steps.called("prepare_folder") == []
    press(screen, "setupFinish")  # the field is empty: the old folder is not what it shows
    assert steps.called("finish") == [] and text_of(screen, "setupFooterText") == "Still to do: Transcripts folder."
    screen.select("test")
    child(screen, QLineEdit, "testEdit").setText(LINK)
    screen._try_link()
    assert text_of(screen, "testMessage") == "Finish Transcripts folder first." and env.links == []
    screen.select("folder")
    env.picked = saved  # back on the saved folder
    press(screen, "folderChoose")
    qtbot.waitUntil(lambda: text_of(screen, "setupFooterText") == "Ready. The rest can wait.", timeout=3000)
    press(screen, "setupFinish")
    assert steps.called("finish") == [("finish",)]


def test_a_folder_job_for_another_path_does_not_release_finish_for_the_path_shown(qtbot, make, steps, world, env, home,
                                                                                    tmp_path, monkeypatch):
    saved, refused, replaced = (tmp_path / name for name in ("saved", "refused", "replaced"))
    passing = {folder_key(saved)}
    checked: list[str] = []

    def repo_problem(settings):  # a folder passes once a job has set it up (the saved one is set up already)
        checked.append(folder_key(settings.transcripts))
        return None if folder_key(settings.transcripts) in passing else "That folder is not set up yet."

    monkeypatch.setattr(setup_screen, "repo_problem", repo_problem)
    world.engine = True
    real_refusals = []

    def prepare(home_, settings, folder, mode, *, identity=None, git=None):
        steps.calls.append(("prepare_folder", folder, mode, identity))
        if real_refusals:
            return real_refusals.pop(0)
        write_values(home_, {"TRANSCRIPTS_PATH": folder.as_posix()}, file_stamp(home_))  # the job really saves its folder
        passing.add(folder_key(folder))
        return StepResult(True, "Folder ready.")

    steps.prepare_folder = prepare
    screen = make(f"KEEP_AS=folder\nTRANSCRIPTS_PATH={saved.as_posix()}\n", marks=("mode",))
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Ready. The rest can wait."
    screen.select("folder")
    env.picked = str(refused)
    press(screen, "folderChoose")
    real_refusals.append(StepResult(False, "That folder is inside Transcript Shelf's own files. Pick another folder."))
    press(screen, "folderUse")
    settled(qtbot, screen)
    press(screen, "setupFinish")
    assert steps.called("finish") == []
    env.picked = str(replaced)  # another folder is prepared ...
    press(screen, "folderChoose")
    gate = hold_prepare_folder(steps)
    press(screen, "folderUse")
    env.picked = str(refused)  # ... and the field goes back to the refused one while it runs
    press(screen, "folderChoose")
    gate.set()
    settled(qtbot, screen)
    assert checked[-1] == folder_key(replaced)  # the follow-up check read the replaced folder, which passes
    assert Path(child(screen, QLineEdit, "folderEdit").text()) == refused
    press(screen, "setupFinish")  # but the folder shown is not the one that passed
    assert steps.called("finish") == [] and text_of(screen, "setupFooterText") == "Still to do: Transcripts folder."
    env.picked = str(replaced)  # the field shows the folder that passed
    press(screen, "folderChoose")
    qtbot.waitUntil(lambda: text_of(screen, "setupFooterText") == "Ready. The rest can wait.", timeout=3000)
    press(screen, "setupFinish")
    assert steps.called("finish") == [("finish",)]


def test_only_a_repaired_settings_file_changes_the_shown_mode(qtbot, make, steps, world, env, home, line):
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    write_settings(home, "KEEP_AS=library\n")  # edited by hand while setup is open (not this task's case): nothing follows it
    press(screen, "programsCheck")
    settled(qtbot, screen)
    assert screen._mode() == "folder" and child(screen, QPushButton, "folderModeFolder").isChecked() and env.saved == []
    line.meta_set(FakeSteps.TEST_ITEM_KEY, "1")  # a test link has run: the mode is locked
    write_settings(home, "NOT_A_NAME=1\n")
    locked = make(None)
    settled(qtbot, locked)
    assert locked._mode() == "library"  # what a file nobody could read falls back to
    write_settings(home, "KEEP_AS=folder\n")  # repaired while setup is open
    press(locked, "programsCheck")
    settled(qtbot, locked)
    assert locked._mode() == "library" and env.saved == []  # a locked mode never changes under the person


def test_an_old_identity_request_does_not_reject_a_new_folder_action(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world, mode="library")
    screen.select("folder")
    steps.folder_results = [StepResult(False, "Git needs your name and email to save the first commit.", needs_identity=True)]
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert child(screen, QWidget, "folderIdentityName").isVisible()
    held = HeldChecks(qtbot, steps)
    press(screen, "folderModeFolder")  # to the other mode and back, before the checks settle
    press(screen, "folderModeLibrary")
    assert not child(screen, QWidget, "folderIdentityName").isVisible()  # the old request is not shown for the new mode
    press(screen, "folderUse")
    held.release_all()
    settled(qtbot, screen)
    assert steps.called("prepare_folder")[-1][2:] == ("library", None)  # it ran: no name and email were asked for first
    assert text_of(screen, "folderResult") == "Folder ready."


def test_an_older_check_does_not_take_the_keyboard_focus_handoff(qtbot, make, steps, world):
    screen = folder_mode(qtbot, make, steps, world)
    press(screen, "engineStart")
    child(screen, QPushButton, "engineCarry").setFocus()
    assert screen.focusWidget() is child(screen, QPushButton, "engineCarry")
    held = HeldChecks(qtbot, steps)
    screen.refresh_checks()  # a check begins ...
    held.began(1)
    world.engine = True
    steps.engines[-1].finish(ENGINE_OK)  # ... and the engine finishes while it is out: the focus goes to its head
    qtbot.waitUntil(lambda: summary(screen, "engine") == "Checking with a test clip", timeout=3000)
    assert screen.focusWidget() is head(screen, "engine")
    held.release(0)  # the older check lands first
    held.began(2)
    assert open_keys(screen) == ["engine"] and screen.focusWidget() is head(screen, "engine")
    held.release(1)  # the confirming check: the engine folds, the folder opens, and the focus goes on with it
    settled(qtbot, screen)
    assert open_keys(screen) == ["folder"] and screen.focusWidget() is head(screen, "folder")
