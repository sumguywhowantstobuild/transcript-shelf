"""First setup's screens (Task 16, half 2): the setup screen, its place in the window, and Settings' Open first setup and
Make it a study library. Offscreen Qt. The logic half (``setup_steps``) is never imported here: the screen takes it as its
``steps`` argument and these tests pass ``FakeSteps`` below, which has exactly the names of the frozen connection. The line
is the in-memory one, the Credential Manager the per-test one, GitHub a fake, and no test reaches the network.

Every state is also drawn in both themes and the narrow layout; with ``T16_SHOTS_DIR`` set the pictures are saved there."""

import dataclasses
import html
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
from fake_github import FakeGitHub, response
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QWidget
from test_theme import contrast

from study_transcriber import credential, engine_setup, setup_screen, theme, ui
from study_transcriber.background import Background
from study_transcriber.engine_setup import SetupResult, SetupStep
from study_transcriber.gate import WorkerGate
from study_transcriber.line import FiledNote, MemoryLine, folder_key
from study_transcriber.notices import Recheck
from study_transcriber.progress import ProgressBox
from study_transcriber.proc import Result
from study_transcriber.repo import MARKER
from study_transcriber.settings import file_stamp, load_settings, write_values
from study_transcriber.settings_screen import SettingsScreen
from study_transcriber.window import MainWindow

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
def make(qtbot, tmp_path, home, bg, steps, line, env, world, github):
    kept: list[QWidget] = []

    def build(settings_text: str | None = None, *, read_only: bool = False, marks=(), width: int = 1000, **overrides):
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
                       read_only_mode=read_only, steps=steps, poll_ms=10, submit=bg.submit, github=github,
                       refresh_path=env.refresh_path,
                       git=lambda *a, **k: Result(128, "", ""), choose_folder=lambda parent, start: env.picked,
                       confirm_push=lambda parent, text: (env.asked.append(text), env.confirm)[1],
                       open_note=lambda rel, folder=None: env.notes.append((rel, folder)), on_saved=env.saved.append,
                       # the running worker files into the folder the settings name (the usual case; a test overrides it)
                       active_folder=lambda: (settings_of().transcripts if settings_of() is not None else None))
        options.update(overrides)
        gate = options.pop("gate", WorkerGate())
        screen = setup_screen.SetupScreen(home, line, settings_of, gate, **options)
        qtbot.addWidget(screen)
        screen.resize(width, 760)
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
    return text_of(screen, f"stepState{key.capitalize()}")


def done_all(steps, line, world) -> None:
    world.engine = True
    world.folder = True
    steps.add_mark(line, "test")


def choose_mode(qtbot, screen, mode: str) -> None:
    press(screen, "modeFolder" if mode == "folder" else "modeLibrary")
    settled(qtbot, screen)


def ready_folder(make, world, mode="folder"):
    """A screen after the mode question, with the folder step done."""
    world.folder = True
    return make(f"KEEP_AS={mode}\n", marks=("mode",))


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
    assert screen.isVisible() and text_of(screen, "setupLabel") == "FIRST SETUP"
    assert text_of(screen, "modeTitle") == "How do you want to keep transcripts?"
    assert text_of(screen, "setupIntro") == INTRO
    # not asked for: the board stays in front
    other = window_with_setup(False)
    assert other.built == [] and other._stack.currentIndex() == 0 and other._setup_page is None


def test_steps_kept_across_close(qtbot, make, steps, line, world, home, env):
    world.folder = True
    first = make("")
    choose_mode(qtbot, first, "folder")
    first.select("shortcut")
    press(first, "shortcutAdd")
    settled(qtbot, first)
    first.select("phone")
    press(first, "phoneLater")
    first.close()
    second = make(None)  # the same working folder and line: a new window opens the screen again
    settled(qtbot, second)
    assert not child(second, QWidget, "modePage").isVisible()  # the question is not asked again
    assert text_of(second, "setupMode") == "KEEP AS FOLDER"
    assert [state_word(second, key) for key in ("programs", "engine", "folder", "phone", "shortcut", "test")] == [
        "DONE", "TO DO", "DONE", "LATER", "DONE", "RECOMMENDED"]
    assert text_of(second, "setupCount") == "4 of 6 done"  # Phone inbox put off on purpose counts as settled
    assert "KEEP_AS=folder" in (home / "settings.env").read_text(encoding="utf-8")
    assert steps.marks(line) == {"mode", "shortcut", "phone-later"}


def test_mode_question_first_and_steps_recheck_on_change(qtbot, make, steps, line, env, home):
    screen = make("")
    settled(qtbot, screen)
    assert child(screen, QWidget, "modePage").isVisible() and not child(screen, QWidget, "setupList").isVisible()
    assert not child(screen, QWidget, "setupFooter").isVisible()
    assert text_of(screen, "modeFolderText") == ("Plain note files in a folder you pick. Nothing else to install. Delete a "
                                                 "note and its link can be filed again.")
    assert text_of(screen, "modeLibraryText") == ("A folder with its own history (Git), an optional private backup on "
                                                  "GitHub, and a table for Obsidian. Needs Git.")
    assert "SUGGESTED" in text_of(screen, "modeFolderTag")
    assert steps.called("program_rows") == []  # nothing is checked before the question is answered
    press(screen, "modeFolder")
    settled(qtbot, screen)
    assert steps.called("save_values") == [("save_values", {"KEEP_AS": "folder"})]
    assert "KEEP_AS=folder" in (home / "settings.env").read_text(encoding="utf-8")
    assert steps.marks(line) == {"mode"} and {"KEEP_AS": "folder"} in env.saved
    assert child(screen, QWidget, "setupList").isVisible() and not child(screen, QWidget, "modePage").isVisible()
    assert steps.called("program_rows")[-1] == ("program_rows", "folder")
    assert text_of(screen, "setupMode") == "KEEP AS FOLDER"
    screen.select("programs")
    git_row = next(i for i in range(4) if text_of(screen, f"programName{i}") == "Git")
    assert text_of(screen, f"programWhy{git_row}") == "optional: needed for a study library"
    # a change: the question again, and the answer is saved at once and every step looks again
    before = len(steps.called("program_rows"))
    press(screen, "setupChange")
    assert child(screen, QWidget, "modePage").isVisible()
    press(screen, "modeLibrary")
    settled(qtbot, screen)
    assert steps.called("save_values")[-1] == ("save_values", {"KEEP_AS": "library"})
    assert len(steps.called("program_rows")) > before and steps.called("program_rows")[-1] == ("program_rows", "library")
    assert text_of(screen, "setupMode") == "KEEP AS LIBRARY"
    git_row = next(i for i in range(4) if text_of(screen, f"programName{i}") == "Git")
    assert text_of(screen, f"programWhy{git_row}") == "Keeps the history of your notes, and the backup."
    screen.select("folder")
    assert child(screen, QWidget, "backupGroup").isVisible()  # the backup is a library's
    # a change that cannot be saved is said, and nothing moves on
    steps.save_problem = "The settings file could not be written, so nothing was saved."
    press(screen, "setupChange")
    press(screen, "modeFolder")
    assert text_of(screen, "modeMessage") == steps.save_problem
    assert text_of(screen, "setupMode") == "KEEP AS LIBRARY"


def test_a_question_that_cannot_be_saved_does_not_mark_the_mode(qtbot, make, steps, line):
    steps.save_problem = "The settings file could not be written, so nothing was saved."
    screen = make("")
    press(screen, "modeFolder")
    assert text_of(screen, "modeMessage") == steps.save_problem
    assert steps.marks(line) == set() and child(screen, QWidget, "modePage").isVisible()


def test_reopened_setup_shows_mode_read_only(qtbot, make, steps, line):
    folder = make("KEEP_AS=folder\n", read_only=True)
    settled(qtbot, folder)
    assert not child(folder, QWidget, "modePage").isVisible()
    assert text_of(folder, "setupModeText") == "Transcripts are kept as a folder."
    assert child(folder, QWidget, "setupModeText").isVisible()
    assert folder.findChild(QPushButton, "setupChange") is None or not folder.findChild(QPushButton, "setupChange").isVisible()
    assert folder.findChild(QPushButton, "modeFolder") is None or not folder.findChild(QPushButton, "modeFolder").isVisible()
    press(folder, "setupBack")
    assert folder.left_count == [1]
    library = make("KEEP_AS=library\n", read_only=True)
    settled(qtbot, library)
    assert text_of(library, "setupModeText") == "Transcripts are kept as a study library."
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
    qtbot.waitUntil(lambda: state_word(screen, "engine") == "NEEDS YOU", timeout=3000)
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
    assert state_word(failing, "engine") == "NEEDS YOU"
    press(failing, "engineProcessor")
    assert steps.called("start_engine")[-1] == ("start_engine", "cpu") and failing.engine_device() == "cpu"
    write_values(home, {"ENGINE_DEVICE": "cpu"}, file_stamp(home))  # the engine setup saves it, as the real one does
    steps.engines[-1].finish(StepResult(True, "Engine works: a 3-second test clip came out as text in 1.4 s."))
    world.engine = True
    qtbot.waitUntil(lambda: state_word(failing, "engine") == "DONE", timeout=3000)
    assert not child(failing, QWidget, "engineProcessor").isVisible()
    assert {"ENGINE_DEVICE": "cpu"} in env.saved
    # a failure that does not offer it shows no button
    world.engine = False
    plain = engine_panel(qtbot, make, steps)
    press(plain, "engineStart")
    steps.engines[-1].finish(StepResult(False, "There is not enough free space for the speech engine."))
    qtbot.waitUntil(lambda: state_word(plain, "engine") == "NEEDS YOU", timeout=3000)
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
    assert text_of(screen, "enginePercent") == "50%" and state_word(screen, "engine") == "WORKING"
    assert not child(screen, QPushButton, "engineStart").isEnabled()
    child(screen, QPushButton, "engineStart").click()
    assert len(steps.called("start_engine")) == 1
    run.finish(StepResult(False, "A refusal."))
    qtbot.waitUntil(lambda: state_word(screen, "engine") == "NEEDS YOU", timeout=3000)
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
    assert state_word(screen, "engine") == "NEEDS YOU"


# ---- programs ----------------------------------------------------------------------------------------------------------

def test_programs_rows_winget_and_ytdlp(qtbot, make, steps, world):
    steps.rows_found = False
    steps.ytdlp_found = False
    steps.git_found = False
    screen = make("KEEP_AS=library\n", marks=("mode",))
    settled(qtbot, screen)
    screen.select("programs")
    assert [text_of(screen, f"programName{i}") for i in range(4)] == ["FFmpeg and FFprobe", "yt-dlp", "Git", "Deno"]
    assert [text_of(screen, f"programTag{i}") for i in range(4)] == ["MISSING", "MISSING", "MISSING", "OPTIONAL"]
    assert text_of(screen, "programWinget0") == "winget install --id Gyan.FFmpeg -e"
    assert text_of(screen, "programWinget3") == "winget install --id DenoLand.Deno -e"
    assert screen.findChild(QLabel, "programWinget1") is None or not screen.findChild(QLabel, "programWinget1").isVisible()
    assert state_word(screen, "programs") == "NEEDS YOU"
    press(screen, "programCopy0")
    assert QApplication.clipboard().text() == "winget install --id Gyan.FFmpeg -e"
    assert child(screen, QPushButton, "ytdlpGet").isVisible()
    press(screen, "ytdlpGet")
    settled(qtbot, screen)
    assert steps.called("fetch_ytdlp") and steps.threads["fetch_ytdlp"] != threading.get_ident()
    assert text_of(screen, "programsMessage") == "yt-dlp is installed."
    assert text_of(screen, "programTag1") == "FOUND" and not child(screen, QPushButton, "ytdlpGet").isVisible()
    # Check again looks again
    before = len(steps.called("program_rows"))
    steps.rows_found = steps.git_found = True
    press(screen, "programsCheck")
    settled(qtbot, screen)
    assert len(steps.called("program_rows")) == before + 1
    assert state_word(screen, "programs") == "DONE" and text_of(screen, "programTag0") == "FOUND"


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
    assert state_word(screen, "programs") == "DONE"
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
    assert state_word(screen, "programs") == "NEEDS YOU"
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


def test_coming_back_to_the_front_before_the_mode_is_answered_looks_at_nothing(qtbot, make, steps, world):
    screen = make("")
    settled(qtbot, screen)
    activation(screen, False)
    activation(screen, True)
    settled(qtbot, screen)
    assert steps.called("program_rows") == []


def test_a_program_installed_while_the_window_was_open_is_seen_when_it_comes_back(qtbot, make, steps, world):
    steps.rows_found = False
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    activation(screen, True)
    activation(screen, False)  # the person goes to PowerShell and installs FFmpeg there
    steps.rows_found = True
    activation(screen, True)
    settled(qtbot, screen)
    assert state_word(screen, "programs") == "DONE" and text_of(screen, "programTag0") == "FOUND"
    assert text_of(screen, "programsChecked") == "Checked just now: everything needed is found."


def test_check_again_says_it_ran_and_what_is_still_missing(qtbot, make, steps, world):
    steps.rows_found = False
    steps.hold_rows = threading.Event()  # the first look is held: nothing has been checked yet
    screen = make("KEEP_AS=library\n", marks=("mode",))
    screen.select("programs")
    label = child(screen, QLabel, "programsChecked")
    assert not label.isVisible()
    steps.hold_rows.set()
    settled(qtbot, screen)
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
    assert text_of(screen, "programTag3") == "OPTIONAL"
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
    assert state_word(screen, "phone") == "OPTIONAL" and text_of(screen, "setupCount") == "1 of 6 done"
    done_mark = child(screen, QPushButton, "stepPrograms").mark
    phone_mark = child(screen, QPushButton, "stepPhone").mark
    assert phone_mark.grab().toImage() != done_mark.grab().toImage()  # a number, not a tick
    screen.select("phone")
    press(screen, "phoneLater")
    assert state_word(screen, "phone") == "LATER"  # the word still tells it from DONE
    assert child(screen, QLabel, "stepStatePhone").property("tone") == child(screen, QLabel, "stepStatePrograms").property("tone")
    assert phone_mark.grab().toImage() == done_mark.grab().toImage()  # the tick, drawn as a done step's is
    assert text_of(screen, "setupCount") == "2 of 6 done"
    assert "LATER" in child(screen, QPushButton, "stepPhone").accessibleName()


@pytest.mark.parametrize("width", [1000, 440])
def test_the_phone_panel_shows_its_title_in_full_and_no_tag_of_its_own(qtbot, make, steps, world, width):
    screen = make("KEEP_AS=folder\n", marks=("mode",), width=width)
    settled(qtbot, screen)
    for later in (False, True):
        if later:
            press(screen, "phoneLater")
            settled(qtbot, screen)
        screen.select("phone")
        qtbot.wait(60)
        title = child(screen, QLabel, "phoneTitle")
        assert title.isVisible() and title.text() == "Phone inbox"
        assert title.width() >= title.fontMetrics().horizontalAdvance("Phone inbox"), (later, title.width())
        panel = child(screen, QWidget, "panelPhone")
        texts = [label.text() for label in panel.findChildren(QLabel) if label.isVisible()]
        assert texts and not any("OPTIONAL" in text for text in texts), texts  # the side list says OPTIONAL or LATER
        assert screen.findChild(QLabel, "phoneOptional") is None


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
    assert state_word(screen, "shortcut") == "OPTIONAL" and state_word(screen, "phone") == "OPTIONAL"
    assert state_word(screen, "engine") == "TO DO"  # a required step keeps its TO DO


def test_try_one_link_is_recommended_and_finish_does_not_wait_for_it(qtbot, window_with_setup, steps, world, line, env):
    world.engine = world.folder = True
    window = window_with_setup(True, "KEEP_AS=folder\n", marks=("mode",))
    (screen,) = window.built
    settled(qtbot, screen)
    assert state_word(screen, "test") == "RECOMMENDED"
    assert text_of(screen, "setupFooterText") == "Everything needed is done."
    screen.select("test")
    words = text_of(screen, "testWords")
    assert words.startswith("Recommended") and "whole path works" in words
    assert "needed to finish" not in words.lower() and "finish" not in words.lower()
    assert text_of(screen, "setupCount") == "3 of 6 done"  # (no Phone, no Shortcut, no link)
    press(screen, "setupFinish")  # no link tried: Finish still goes
    assert steps.called("finish") == [("finish",)] and screen.finished_count == [1]
    assert "test" not in steps.marks(line)


def test_try_one_link_states_still_follow_the_link(qtbot, make, steps, world, line):
    screen = three_done(qtbot, make, steps, world)
    assert state_word(screen, "test") == "RECOMMENDED"
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    qtbot.waitUntil(lambda: state_word(screen, "test") == "WORKING", timeout=3000)
    item = worker_takes(line)
    line.done(item.id, filed_note(item.id))
    qtbot.waitUntil(lambda: state_word(screen, "test") == "DONE", timeout=3000)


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
        shot = child(screen, QWidget, "panelShortcut").grab()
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
    assert state_word(screen, "folder") == "TO DO"  # asking for a name is not a failure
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
    assert state_word(screen, "folder") == "DONE" and not child(screen, QWidget, "folderIdentityName").isVisible()


def test_folder_mode_folder_step_says_other_software_and_asks_no_identity(qtbot, make, steps, world):
    screen = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, screen)
    screen.select("folder")
    assert text_of(screen, "folderNote") == OTHER_SOFTWARE and child(screen, QWidget, "folderNote").isVisible()
    assert not child(screen, QWidget, "backupGroup").isVisible()
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert steps.called("prepare_folder")[-1][2:] == ("folder", None)
    # a refusal is shown in the panel, the other steps carry on
    steps.folder_results = [StepResult(False, "That folder is inside Transcriber's own files. Pick another folder.")]
    press(screen, "folderUse")
    settled(qtbot, screen)
    assert text_of(screen, "folderResult") == "That folder is inside Transcriber's own files. Pick another folder."
    assert state_word(screen, "folder") == "NEEDS YOU"
    screen.select("shortcut")
    press(screen, "shortcutAdd")
    settled(qtbot, screen)
    assert state_word(screen, "shortcut") == "DONE"


def test_test_push_only_after_private_and_confirm(qtbot, make, steps, world, env, github, home, tmp_path):
    screen = ready_folder(make, world, mode="library")
    settled(qtbot, screen)
    screen.select("folder")
    edit = child(screen, QLineEdit, "backupEdit")
    # an answer that is not "private": nothing is asked and nothing is pushed
    for answer, words in (("public", "This repository is public, so nothing is pushed to it. Make it private first."),
                          ("unknown", "Could not tell if it is private. Check the internet connection and try again."),
                          ("not-github", "That is not a GitHub address. Use https://github.com/owner/name or "
                                         "git@github.com:owner/name.git.")):
        steps.backup_answer = answer
        edit.setText(BACKUP)
        press(screen, "backupTest")
        settled(qtbot, screen)
        assert text_of(screen, "backupResult") == words, answer
        assert env.asked == [] and steps.called("test_push") == []
    assert steps.threads["check_backup"] != threading.get_ident()
    # private, but the person says no: nothing is pushed
    steps.backup_answer = "private"
    env.confirm = False
    press(screen, "backupTest")
    settled(qtbot, screen)
    # the text says what is really sent: the library's whole history, its notes now and every note deleted or changed
    # before (the count comes from the folder, on the background thread), not "an empty commit"
    assert env.asked == [f"Send a test to the backup? This sends the library's whole history to {BACKUP}: the notes in it "
                         f"(3 now), their earlier versions and every note deleted before."]
    assert steps.called("test_push") == []
    assert steps.threads["library_note_count"] != threading.get_ident()
    assert text_of(screen, "backupResult") == "Private repository. Nothing was sent."
    # a count of 0 (none now, or not readable) is left out, never shown as "0 now"; the rest of the words always stand
    for count, words in ((1, " (1 now)"), (0, "")):
        steps.note_count = count
        env.asked.clear()
        press(screen, "backupTest")
        settled(qtbot, screen)
        assert env.asked == [f"Send a test to the backup? This sends the library's whole history to {BACKUP}: the notes in "
                             f"it{words}, their earlier versions and every note deleted before."]
    steps.note_count = 3
    # private and yes: the test push goes, for the address and the folder that were checked
    env.confirm = True
    press(screen, "backupTest")
    settled(qtbot, screen)
    saved_folder = load_settings(home, {"USERPROFILE": str(tmp_path / "profile")}).transcripts
    assert steps.called("test_push") == [("test_push", BACKUP, saved_folder)]
    assert steps.threads["test_push"] != threading.get_ident()
    assert text_of(screen, "backupResult") == "Backup works: a test push to GitHub went through."
    assert {"TRANSCRIPTS_REMOTE": BACKUP} in env.saved  # the running worker uses the address from now on (finding 17)
    assert steps.push_github is github  # the step's own privacy check uses the screen's client, never another (finding 33)
    # an address edited while the check was out: its answer is about another address and is dropped
    env.asked.clear()
    steps.calls.clear()
    gate = threading.Event()
    real_check = steps.check_backup

    def slow(address, folder, github=None, git=None):
        gate.wait(5)
        return real_check(address, folder, github, git)

    steps.check_backup = slow
    press(screen, "backupTest")
    edit.setText(BACKUP + "x")
    gate.set()
    settled(qtbot, screen)
    assert env.asked == [] and steps.called("test_push") == []
    # no address typed: nothing to test
    edit.setText("")
    press(screen, "backupTest")
    assert text_of(screen, "backupResult") == "No backup address, so nothing is pushed."


def test_test_push_needs_the_folder_first(qtbot, make, steps, world, env):
    screen = make("KEEP_AS=library\n", marks=("mode",))
    settled(qtbot, screen)
    screen.select("folder")
    child(screen, QLineEdit, "backupEdit").setText(BACKUP)
    press(screen, "backupTest")
    settled(qtbot, screen)
    assert text_of(screen, "backupResult") == "Use this folder first, then test the backup."
    assert steps.called("check_backup") == [] and steps.called("test_push") == []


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
    assert state_word(screen, "phone") == "OPTIONAL"
    press(screen, "phoneOpen")  # the window's own hook: Settings' Phone setup, its back leading here
    page = window._settings_page
    assert page is not None and window._stack.currentWidget() is page
    assert page.phone_page.isVisible() and page.phone_page.backButton.text() == "‹ First setup"
    # a name and a key saved over there ...
    write_values(home, {"INBOX_REPO": "someone/made-up-inbox"}, file_stamp(home))
    credential.save(canary)
    page.phone_page.backButton.click()
    assert window._settings_page is None and window._stack.currentWidget() is screen
    qtbot.waitUntil(lambda: state_word(screen, "phone") == "DONE", timeout=3000)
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
    assert text_of(done, "shortcutInstalled") == "Made by the installer." and state_word(done, "shortcut") == "DONE"
    assert not child(done, QPushButton, "shortcutAdd").isVisible()
    steps.installed = False
    source = make("KEEP_AS=folder\n", marks=("mode",))
    settled(qtbot, source)
    source.select("shortcut")
    assert state_word(source, "shortcut") == "OPTIONAL"  # not made and not put off: optional, never "to do"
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
    assert "shortcut" in steps.marks(line) and state_word(source, "shortcut") == "DONE"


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
    assert state_word(screen, "test") == "WORKING"
    taken = worker_takes(line)
    qtbot.waitUntil(lambda: text_of(screen, "testBusy").startswith("download"), timeout=3000)
    # another note is filed later, by another link: the line says which one is this link's
    line.add("https://vm.tiktok.com/ZMother2/", "")
    line.done(taken.id, filed_note(taken.id, title=HOSTILE))
    line.next()
    line.done(2, filed_note(2, title="Someone else's talk", rel="tiktok/other.md", at=time.time() + 5))
    qtbot.waitUntil(lambda: child(screen, QWidget, "testDone").isVisible(), timeout=3000)
    assert text_of(screen, "testFiled") == f"Filed: {HOSTILE} (TikTok)."
    assert child(screen, QLabel, "testFiled").textFormat() == Qt.TextFormat.PlainText
    assert "test" in steps.marks(line) and state_word(screen, "test") == "DONE"
    press(screen, "testOpen")
    assert env.notes == [("tiktok/2026-11-27-a.md", None)]  # with the folder the note was filed in (None: not recorded)


def test_try_one_link_failed_shows_row_words_and_try_again(qtbot, make, steps, world, env, line):
    screen = three_done(qtbot, make, steps, world)
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    item = worker_takes(line)
    line.fail(item.id, "download", "Could not download that video. It may be private or removed.")
    qtbot.waitUntil(lambda: state_word(screen, "test") == "NEEDS YOU", timeout=3000)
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
    assert text_of(screen, "setupFooterText") == "Still to do: Speech engine, Transcripts folder."
    press(screen, "setupFinish")
    assert text_of(screen, "setupFooterText").startswith("Still to do:") and window._setup_page is screen
    assert steps.called("finish") == [] and screen.finished_count == []
    done_all(steps, line, world)
    screen.refresh_checks()
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Everything needed is done."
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


# ---- the fix round: backup bound to its folder (5), the folder the worker uses (8), publishing (9), mode lock (10), failed clip
# (15), Finish and the mode (16), the filed note (21, 22), the sealed check (23), the full list (25), Settings after (26) ----------

def hold_backup_check(steps):
    """A backup check that waits until the returned event is set (it runs on the background thread)."""
    gate = threading.Event()
    real = steps.check_backup

    def slow(address, folder, github=None, git=None):
        gate.wait(5)
        return real(address, folder, github, git)

    steps.check_backup = slow
    return gate


def test_the_test_push_is_for_the_folder_the_check_was_made_for(qtbot, make, steps, world, env, home, tmp_path):
    other = tmp_path / "another-library"

    def confirm(parent, text):
        env.asked.append(text)
        write_values(home, {"TRANSCRIPTS_PATH": str(other)}, file_stamp(home))  # the folder changes while the question is up
        return True

    world.folder = True
    screen = make("KEEP_AS=library\n", marks=("mode",), confirm_push=confirm)
    settled(qtbot, screen)
    checked_folder = load_settings(home, {"USERPROFILE": str(tmp_path / "profile")}).transcripts
    screen.select("folder")
    child(screen, QLineEdit, "backupEdit").setText(BACKUP)
    press(screen, "backupTest")
    settled(qtbot, screen)
    [(_, address, folder)] = steps.called("test_push")
    # the step is given the folder the check was made for, not whatever the file says now (it refuses when they differ)
    assert (address, folder) == (BACKUP, checked_folder) and steps.pushed_settings[0].transcripts == other


def test_a_pending_backup_check_is_dropped_when_the_mode_or_the_folder_changes(qtbot, make, steps, world, env):
    gate = hold_backup_check(steps)
    screen = ready_folder(make, world, mode="library")
    settled(qtbot, screen)
    screen.select("folder")
    child(screen, QLineEdit, "backupEdit").setText(BACKUP)
    press(screen, "backupTest")
    press(screen, "setupChange")  # the mode changes while the check is out
    press(screen, "modeFolder")
    gate.set()
    settled(qtbot, screen)
    assert env.asked == [] and steps.called("test_push") == []
    # and the folder: a new folder is being used while the check is out
    gate2 = hold_backup_check(steps)
    press(screen, "setupChange")
    press(screen, "modeLibrary")
    settled(qtbot, screen)
    screen.select("folder")
    child(screen, QLineEdit, "backupEdit").setText(BACKUP)
    press(screen, "backupTest")
    press(screen, "folderUse")
    gate2.set()
    settled(qtbot, screen)
    assert env.asked == [] and steps.called("test_push") == []
    assert child(screen, QPushButton, "backupTest").isEnabled()


def test_a_failed_test_clip_keeps_both_recovery_buttons_even_when_the_engine_files_pass(qtbot, make, steps, world, env):
    screen = engine_panel(qtbot, make, steps)
    press(screen, "engineStart")
    world.engine = True  # the installation is whole: the engine check finds nothing wrong
    clip = "The engine ran but the test clip did not come out right. Run the setup again."
    steps.engines[-1].finish(StepResult(False, clip, offer_processor=True))
    qtbot.waitUntil(lambda: state_word(screen, "engine") == "NEEDS YOU", timeout=3000)
    settled(qtbot, screen)  # the checks came back and said the engine is there
    assert state_word(screen, "engine") == "NEEDS YOU" and text_of(screen, "engineResult") == clip
    assert child(screen, QPushButton, "engineStart").isVisible() and child(screen, QPushButton, "engineProcessor").isVisible()
    assert "Speech engine" in text_of(screen, "setupFooterText")  # and Finish still needs it
    press(screen, "engineProcessor")  # a new run replaces the failure
    steps.engines[-1].finish(StepResult(True, "Engine works: a 3-second test clip came out as text in 1.4 s."))
    qtbot.waitUntil(lambda: state_word(screen, "engine") == "DONE", timeout=3000)
    assert not child(screen, QPushButton, "engineProcessor").isVisible()


def test_finish_does_not_accept_the_checks_of_the_previous_mode(qtbot, make, steps, world, line):
    world.engine = world.folder = True
    screen = make("KEEP_AS=folder\n", marks=("mode", "test"))
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Everything needed is done."
    steps.hold_rows = threading.Event()  # the new mode's checks are held
    press(screen, "setupChange")
    press(screen, "modeLibrary")
    press(screen, "setupFinish")
    assert steps.called("finish") == [] and screen.finished_count == []
    assert text_of(screen, "setupFooterText").startswith("Still to do:")
    steps.hold_rows.set()
    settled(qtbot, screen)
    assert text_of(screen, "setupFooterText") == "Everything needed is done."
    # a check that breaks leaves nothing of the earlier result to finish on
    steps.hold_rows = None
    steps.rows_error = True
    screen.refresh_checks()
    settled(qtbot, screen)
    press(screen, "setupFinish")
    assert steps.called("finish") == [] and text_of(screen, "setupFooterText").startswith("Still to do:")


def test_the_mode_cannot_change_once_a_test_link_has_run(qtbot, make, steps, world, env, line):
    screen = three_done(qtbot, make, steps, world)
    change = child(screen, QPushButton, "setupChange")
    assert change.isEnabled()
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    assert not change.isEnabled()
    assert "The mode can't change once a test link has run." in html.unescape(change.toolTip())
    screen._change_mode()  # not by a call either
    assert not child(screen, QWidget, "modePage").isVisible()
    reopened = make(None)  # the link's number is kept, so it is still locked
    settled(qtbot, reopened)
    assert not child(reopened, QPushButton, "setupChange").isEnabled()


def test_a_note_filed_without_a_filing_id_is_still_found_by_the_line(qtbot, make, steps, world, line):
    screen = three_done(qtbot, make, steps, world)  # a written X post: its filed row has no filing id
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    item = worker_takes(line)
    line.done(item.id, filed_note(None, title="A post's words", platform="x", rel="x/2026-11-27-a.md"))
    qtbot.waitUntil(lambda: child(screen, QWidget, "testDone").isVisible(), timeout=3000)
    assert text_of(screen, "testFiled") == "Filed: A post's words (X)." and "test" in steps.marks(line)


def test_two_notes_without_ids_are_not_guessed_between(qtbot, make, steps, world, line):
    screen = three_done(qtbot, make, steps, world)
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    item = worker_takes(line)
    line._filed.append(filed_note(None, title="Someone else's post", platform="x", rel="x/other.md", at=time.time() + 1))
    line.done(item.id, filed_note(None, title="Mine", platform="x", rel="x/mine.md"))
    qtbot.waitUntil(lambda: child(screen, QWidget, "testDone").isVisible(), timeout=3000)
    assert text_of(screen, "testFiled") == "Filed. Its note is in the transcripts folder."  # filed, and no name taken on a guess
    assert not child(screen, QPushButton, "testOpen").isVisible() and "test" in steps.marks(line)


def test_a_filing_the_day_after_the_link_was_added_is_still_its_own(qtbot, make, steps, world, line):
    yesterday = time.time() - 86400
    screen = three_done(qtbot, make, steps, world, wall=lambda: yesterday)  # the link was added the day before today
    child(screen, QLineEdit, "testEdit").setText(LINK)
    press(screen, "testRun")
    item = worker_takes(line)
    line.done(item.id, filed_note(item.id, title="Filed across midnight", at=yesterday + 10))
    qtbot.waitUntil(lambda: child(screen, QWidget, "testDone").isVisible(), timeout=3000)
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
    qtbot.waitUntil(lambda: child(screen, QWidget, "testDone").isVisible(), timeout=3000)
    press(screen, "testOpen")
    assert env.notes == [("tiktok/2026-11-27-a.md", here)]
    # a note filed in another folder than the one in use now is not opened from here: the board's own rule
    elsewhere = make(None)
    settled(qtbot, elsewhere)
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
    assert asked == [] and state_word(screen, "phone") == "OPTIONAL" and state_word(screen, "programs") == "DONE"  # the checks came back
    credential.save(canary)  # the per-test entry (never the real one)
    monkeypatch.setattr(credential, "exists", lambda: asked.append(1) or real_exists())
    saved = make("KEEP_AS=folder\nINBOX_REPO=someone/made-up-inbox\n", marks=("mode",))
    settled(qtbot, saved)
    assert asked and state_word(saved, "phone") == "DONE"  # with an inbox name it is asked (existence only)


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
    assert text_of(screen, "statusLine") == "Restart Transcriber to use the new folder first."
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
    qtbot.waitUntil(lambda: state_word(screen, "test") == "NEEDS YOU", timeout=3000)
    seen = []
    for label in screen.findChildren(QLabel):
        if HOSTILE in label.text():
            seen.append(label.objectName())
            assert label.textFormat() == Qt.TextFormat.PlainText, label.objectName()
            assert label.text() == HOSTILE or label.text().endswith(HOSTILE), label.text()
    assert {"engineCard", "testMessage"} <= set(seen), seen  # both were found, so the check is not empty
    # the filed title, the folder text and the failure of the clip all go through the same helper
    line.retry(item.id)
    taken = worker_takes(line)
    line.done(taken.id, filed_note(taken.id, title=HOSTILE))
    qtbot.waitUntil(lambda: child(screen, QWidget, "testDone").isVisible(), timeout=3000)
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


def test_every_state_has_its_word_and_a_spoken_name(qtbot, make, steps, world, line):
    steps.rows_found = False
    screen = make("KEEP_AS=folder\n", marks=("mode", "phone-later"))
    settled(qtbot, screen)
    for number, key in enumerate(FakeSteps.STEPS, start=1):
        button = child(screen, QPushButton, f"step{key.capitalize()}")
        word = state_word(screen, key)
        name = button.accessibleName()
        assert word in {"DONE", "NEEDS YOU", "WORKING", "TO DO", "LATER", "OPTIONAL", "RECOMMENDED"}
        assert str(number) in name and word.lower() in name.lower(), (key, name)  # not colour alone: spoken as well
    assert "selected" in child(screen, QPushButton, "stepPrograms").accessibleName()
    assert "selected" not in child(screen, QPushButton, "stepEngine").accessibleName()
    world.engine = world.folder = True
    steps.rows_found = True
    screen.refresh_checks()
    settled(qtbot, screen)
    assert child(screen, QPushButton, "stepPrograms").accessibleName().startswith("Step 1, Programs, DONE")


STATES = ["question", "programs-missing", "programs-found", "engine-idle", "engine-busy", "engine-failed", "engine-done",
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
        for area in screen.findChildren(QWidget, "setupPanelScroll"):
            assert area.horizontalScrollBar().maximum() == 0, state
        assert screen.minimumSizeHint().width() <= max(width, 400), (state, screen.minimumSizeHint())
        image.save(str(folder_out / f"{state}-{mode}-{width}.png"))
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
    if state == "question":
        return make("", width=width)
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


def test_backup_address_reaches_the_worker_only_for_its_own_folder(qtbot, make, steps, world, env, tmp_path):
    # Review finding 28: setup reopened after another folder was saved for the next start, while the worker still files into
    # the old one. The test push is for the saved folder; its address must not reach the worker of the other folder, or that
    # library's history would go to a backup the person approved only for the new one.
    world.folder = True
    elsewhere = tmp_path / "the-folder-the-worker-files-into"
    for active in (lambda: elsewhere, lambda: None):  # another folder, and no worker running at all
        env.saved.clear()
        steps.calls.clear()
        screen = make("KEEP_AS=library\n", marks=("mode",), active_folder=active)
        settled(qtbot, screen)
        screen.select("folder")
        child(screen, QLineEdit, "backupEdit").setText(BACKUP)
        steps.backup_answer = "private"
        env.confirm = True
        press(screen, "backupTest")
        settled(qtbot, screen)
        assert len(steps.called("test_push")) == 1  # the push itself still goes, for the folder that was checked
        assert text_of(screen, "backupResult") == "Backup works: a test push to GitHub went through."
        assert not any("TRANSCRIPTS_REMOTE" in change for change in env.saved)
