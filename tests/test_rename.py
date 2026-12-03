"""Task 0c: the app is called Transcript Shelf wherever people and Windows see its name, and nothing that an existing
library carries was renamed with it.

The library a 0.2.0 build made lives in ``tests/data/library_0_2_0`` (made by that code, with its labels in ``labels.json``);
the renamed code has to read it, file into it and back it up, and has to write the same labels byte for byte. Task 0e
renamed the code itself (``transcript_shelf``, the project ``transcript-shelf``): ``test_no_old_package_name_is_left``.
Task 0f renamed the GitHub repository to ``transcript-shelf``, so its old address is no longer allowed anywhere (the old-name
check below catches it, and ``test_the_releases_path_and_guide_address_name_the_renamed_repository`` names the new one)."""

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import types
import uuid
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QAbstractButton, QLabel, QLineEdit

import fake_credential
from transcript_shelf import (
    captions_store, commit, credential, engine_setup, instance, lock, mutex, net, phone_screen, repo, resources, settings,
    theme, uninstall,
)
from transcript_shelf import setup_steps as steps
from transcript_shelf import cli
from transcript_shelf.checker import check_file
from transcript_shelf.commit import push_backup
from transcript_shelf.line import MemoryLine
from transcript_shelf.linestore import LineStore
from transcript_shelf.proc import run as real_run
from transcript_shelf.progress import ProgressBox
from transcript_shelf.settings import Settings
from transcript_shelf.tray import TrayIcon
from transcript_shelf.window import MainWindow
from test_cli import told, tools, ytdlp_calls  # noqa: F401  (fixtures: the fake yt-dlp, engine and FFprobe, and no real window)
from test_commit import git, local_identity, make_bare
from test_packaging import ISS, PACKAGING, directives, iss_lines, section_entries

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "src" / "transcript_shelf"
FIXTURE = Path(__file__).parent / "data" / "library_0_2_0"
LABELS = json.loads((FIXTURE / "labels.json").read_text(encoding="utf-8"))

OLD_APP_ID = "{{BEC4A486-3D95-4302-993F-95EA9B80CF7A}"
NEW_APP_ID = "{{77071219-F937-4B32-8466-11D08C3726E5}"
OLD_KEY_TARGET = "study-transcriber/inbox-key"

# What stays, each by its exact text: the labels an existing library or working folder carries (from the 0.2.0 fixture), the
# stored name of the marker's file inside the package and the dated design file's name. (The GitHub address was allowed
# until Task 0f renamed the repository; the old one is now caught like any other old name.)
ALLOWED = sorted({
    *(value for value in LABELS.values() if isinstance(value, str) and re.search(r"(?i)transcriber", value)),
    "study-transcriber-repo.txt",
    "study-transcriber-design.md", "transcriber.spec",
}, key=len, reverse=True)

# The old product name as a person or Windows could see it: the long name, the capitalised name, the old program names, the
# old command and the old environment variables. The lower-case word on its own ("the transcriber" for the speech engine)
# is an ordinary noun and is not the name.
OLD_NAME = re.compile(
    r"(?i:study[ -]transcriber)|STUDY_TRANSCRIBER|\b(?:Transcriber|TRANSCRIBER)\b|TranscriberApp|\btranscriber\.exe|"
    r"\bTranscriber-Setup|\btranscriber (?:add|run|check|command|--cleanup)\b|`transcriber`|[\"']transcriber[\"']|"
    r"\btranscriber-(?:inbox|uninstall)|\bsend-to-transcriber|\bSend to transcriber|\btranscriber-installer|"
    r"^[ \t]*transcriber[ \t]*$", re.MULTILINE)  # (the last: a label or line that is only the old command word)


def old_names_in(text: str) -> list[str]:
    for allowed in ALLOWED:
        text = text.replace(allowed, "")
    return [found.group(0) for found in OLD_NAME.finditer(text)]


def shown_strings(path: Path) -> list[str]:
    """Every string a Python file holds that is not a docstring (a docstring is read by developers, not shown)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                docstrings.add(id(first.value))
    return [node.value for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings]


# ---- the old names are caught --------------------------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "Open Transcriber again", "Study transcriber", "study-transcriber folder", "TranscriberApp.exe", "transcriber.exe",
    "use transcriber add to", "`transcriber`", "STUDY_TRANSCRIBER_HOME", "Transcriber-Setup-0.2.0.exe",
    "you/transcriber-inbox", "Send to transcriber", "send-to-transcriber.json", "transcriber-uninstall.txt",
    # Review finding 13: a heading in capitals, the name inside a longer capitalised label, and a label that is only the old
    # command word (a string's quotes are gone by the time it is read, so the whole text is looked at).
    "TRANSCRIBER", "OPEN TRANSCRIBER", "TRANSCRIBER SETTINGS", "transcriber", "  transcriber\n", "Settings\ntranscriber\nHelp",
])
def test_the_old_name_check_fires_on_every_old_spelling(text):
    assert old_names_in(text) != []


@pytest.mark.parametrize("text", [
    "Open Transcript Shelf again", "The transcriber did not finish", "the names the transcriber should spell",
    "python -m transcript_shelf", "src/transcript_shelf/engine", ".study-transcriber-repo", "refs/study-transcriber/pushed/ab",
    "https://github.com/sumguywhowantstobuild/transcript-shelf/releases", "tshelf add", "TranscriptShelf-Setup-0.2.0.exe",
    "TRANSCRIPT SHELF", "THE SPEECH ENGINE", "The transcriber wrote the captions", "Names the transcriber should spell correctly.",
    "transcribe", "transcribers",
])
def test_the_old_name_check_lets_the_new_name_and_what_stays_pass(text):
    assert old_names_in(text) == []


# ---- real git, in a place of its own --------------------------------------------------------------------------------

@pytest.fixture
def git_isolated(tmp_path, monkeypatch):
    """Review finding 4: the two tests that run real git (``init``, ``add``, ``commit``, ``update-ref``, ``push``) never meet
    the caller's repository or settings. Every ``GIT_*`` variable the caller carries (``GIT_DIR``, ``GIT_WORK_TREE``,
    ``GIT_INDEX_FILE``, an identity, extra config) is cleared first; then git reads a global config of the test's own (an
    identity, no signing, no hooks, no auto line-ending change) and no system config, and may speak only to local files.
    (As ``git_env`` in test_setup_steps, plus the repository-selection variables.)"""
    for name in [name for name in os.environ if name.upper().startswith("GIT_")]:
        monkeypatch.delenv(name)
    config = tmp_path / "gitconfig"
    config.write_text("[commit]\n\tgpgsign = false\n[core]\n\tautocrlf = false\n\thooksPath = " + (tmp_path / "no-hooks").as_posix()
                      + "\n[init]\n\tdefaultBranch = master\n[protocol]\n\tallow = never\n[protocol \"file\"]\n\tallow = always\n"
                      + "[user]\n\tname = MU Person\n\temail = mu@example.invalid\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return config


@pytest.fixture
def callers_git_overrides(tmp_path, monkeypatch):
    """A caller that carries repository-selection variables (a hook, a shell): ``GIT_DIR`` and ``GIT_WORK_TREE`` name its own
    repository, ``GIT_INDEX_FILE`` its index, and an identity is set. Put in place before ``git_isolated`` runs."""
    caller = tmp_path / "callers-repo"
    subprocess.run(["git", "init", "-q", str(caller)], check=True, capture_output=True)
    for name, value in (("GIT_DIR", str(caller / ".git")), ("GIT_WORK_TREE", str(caller)), ("GIT_INDEX_FILE", str(tmp_path / "idx")),
                        ("GIT_AUTHOR_NAME", "Someone Else")):
        monkeypatch.setenv(name, value)
    return caller


def test_the_git_fixture_clears_what_would_point_git_at_another_repository(tmp_path, callers_git_overrides, git_isolated):
    """With those variables carried in, git still works in the folder it is given, and the caller's repository is not touched."""
    caller = callers_git_overrides
    before = (caller / ".git" / "HEAD").read_bytes()
    assert not [name for name in os.environ if name.startswith("GIT_") and name not in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")]
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True, capture_output=True)
    (work / "a.txt").write_text("MU\n", encoding="utf-8")
    git(work, "add", "--", "a.txt")
    git(work, "commit", "-q", "-m", "MU")
    assert git(work, "rev-parse", "--git-dir").stdout.strip() == ".git"
    assert git(work, "log", "-1", "--format=%an").stdout.strip() == "MU Person"
    assert (caller / ".git" / "HEAD").read_bytes() == before and not (tmp_path / "idx").exists()
    assert git(caller, "rev-parse", "--verify", "--quiet", "HEAD", check=False).returncode != 0  # no commit landed there


# ---- test_library_format_labels_are_unchanged -----------------------------------------------------------------------

def test_library_format_labels_are_unchanged(tmp_path, git_isolated):
    """Every label an existing library, its git repository or the working folder carries is what the 0.2.0 code wrote, byte for
    byte (``labels.json`` and the files beside it were made by that code)."""
    assert len(LABELS) >= 15 and (FIXTURE / "library" / ".study-transcriber-repo").is_file()  # something to compare
    assert repo.MARKER == LABELS["library_marker_file"] == ".study-transcriber-repo"
    shipped = resources.path(LABELS["scaffold_marker_stored_as"]).read_bytes()
    assert shipped == (FIXTURE / "library" / LABELS["library_marker_file"]).read_bytes()  # the marker's text, every byte
    assert shipped.decode("utf-8") == LABELS["library_marker_text"]
    assert resources.FOLDER_SCAFFOLD["study-transcriber-repo.txt"] == resources.REQUIRED_SCAFFOLD["study-transcriber-repo.txt"]
    assert resources.REQUIRED_SCAFFOLD["study-transcriber-repo.txt"] == LABELS["library_marker_file"]

    assert captions_store.OWNED_MARKER == engine_setup.OWNED_MARKER == LABELS["captions_marker_file"] == ".study-transcriber-owned"
    home = tmp_path / "home"
    home.mkdir()
    srt = tmp_path / "made.srt"
    srt.write_bytes(b"1\n00:00:00,000 --> 00:00:02,000\nMade-up caption.\n")
    assert captions_store.keep_captions(home, 7, srt) == "kept"
    made = (home / "captions" / captions_store.OWNED_MARKER).read_bytes()
    assert made == (FIXTURE / "working" / "captions" / ".study-transcriber-owned").read_bytes()  # as the 0.2.0 code wrote it
    assert made.decode("utf-8").replace("\r\n", "\n") == LABELS["captions_marker_text"]
    engine = tmp_path / "engine"
    engine.mkdir()
    engine_setup._write_marker(engine)
    assert (engine / engine_setup.OWNED_MARKER).read_bytes() == (FIXTURE / "working" / "engine" / ".study-transcriber-owned").read_bytes()

    assert steps.SETUP_ID_FILE == LABELS["setup_id_file"] == "study-transcriber-setup"  # fixed names inside a library's .git
    assert steps.CONVERSION_ID_FILE == LABELS["conversion_id_file"] == "study-transcriber-conversion"
    (tmp_path / "scratch" / ".git").mkdir(parents=True)
    assert steps._write_pathspec_file(tmp_path / "scratch", ["a.md"]).name.startswith(LABELS["pathspec_file_prefix"])
    assert commit.pushed_ref(LABELS["pushed_ref_address"]) == LABELS["pushed_ref"]  # the whole ref, the hash included
    assert LABELS["pushed_ref"].startswith(LABELS["pushed_ref_prefix"])
    assert lock.COMMAND_MARK == LABELS["lock_mark_file"]
    assert lock.MARK_TOKEN == LABELS["lock_mark_token"].encode("ascii")  # a mark an old command left is still read

    # And a library first setup makes today still holds those labels in its git folder (real git, a test identity).
    folder = tmp_path / "Library"
    first = Settings(transcripts=folder, transcripts_remote="", engine=home / "engine", ytdlp=home / "yt-dlp.exe",
                     word_list="MU-word.", home=home, keep_as="folder")
    assert steps.prepare_folder(home, first, folder, "library").ok
    assert sorted(p.name for p in (folder / ".git").iterdir() if p.name.startswith("study-transcriber")) == \
        LABELS["git_dir_files_after_first_setup"] == ["study-transcriber-setup"]
    assert (folder / LABELS["library_marker_file"]).read_bytes() == shipped


# ---- test_an_existing_library_opens_after_the_rename ----------------------------------------------------------------

def old_ref(address: str) -> str:
    """The ref the 0.2.0 code recorded what it had pushed under (its prefix from ``labels.json``, its own hash of the address)."""
    return LABELS["pushed_ref_prefix"] + hashlib.sha256(address.encode("utf-8")).hexdigest()[:24]


def test_an_existing_library_opens_after_the_rename(tmp_path, monkeypatch, git_isolated, told, tools, ytdlp_calls, capsys):
    monkeypatch.setattr(commit, "backup_privacy", lambda remote, github=None, git=None, cwd=None: "private")
    folder = tmp_path / "transcripts"
    shutil.copytree(FIXTURE / "library", folder)
    subprocess.run(["git", "init", "-q", "-b", "main", str(folder)], check=True, capture_output=True)
    local_identity(folder)
    git(folder, "add", "--", ".")
    git(folder, "commit", "-q", "-m", "transcripts: start")
    bare = make_bare(tmp_path / "remote.git")
    git(folder, "remote", "add", "origin", str(bare))
    address = str(bare)
    # What the 0.2.0 code recorded after its last push. The bare remote is left empty on purpose: if the renamed code could not
    # find this record it would count both notes as unsent (a remote that holds the old commits would let it read them back).
    git(folder, "update-ref", old_ref(address), "HEAD")
    assert commit.pushed_ref(address) == old_ref(address)  # (the whole ref, the same bytes)

    home = tmp_path / "home"
    home.mkdir()
    shutil.copytree(FIXTURE / "working" / "captions", home / "captions")
    shutil.copytree(FIXTURE / "working" / "engine", home / "engine")
    kept = Settings(transcripts=folder, transcripts_remote=address, engine=home / "engine", ytdlp=home / "yt-dlp.exe",
                    word_list="MU-word.", home=home, keep_as="library")

    # It opens: first setup takes the folder as the library it is, and the checks Settings makes agree.
    assert repo.repo_problem(kept) is None and commit.marker_committed(folder)
    taken = steps.prepare_folder(home, kept, folder, "library")
    assert taken.ok and taken.kept == () and "Folder ready" in taken.message

    # It recognises what a 0.2.0 build filed (the note's own front matter: ``video_id`` and ``url``; the note was written by that
    # code, from the tree at the commit before this task), and files a new link with the command, the way the window's worker does.
    old_rel = "youtube/2026-11-20-mu-a-made-up-talk-MUone.md"
    old_link, new_link = "https://www.youtube.com/v/MUone", "https://www.youtube.com/v/MUtwo"
    assert check_file(folder, old_rel) == []
    assert repo.find_existing(folder, "youtube", "MUone") == folder / old_rel
    assert repo.find_by_url(folder, "youtube", old_link) == folder / old_rel
    (home / "settings.env").write_text(
        f"TRANSCRIPTS_PATH={folder}\nKEEP_AS=library\nENGINE_PATH={home / 'engine'}\nYTDLP_PATH={home / 'yt-dlp.exe'}\n", encoding="utf-8")
    store = LineStore(home / "line.db", folder=folder)
    store.meta_set(steps.SETUP_DONE_KEY, "1")
    store.close()
    env = {"TRANSCRIPT_SHELF_HOME": str(home), "USERPROFILE": str(tmp_path / "profile"), "LOCALAPPDATA": str(tmp_path / "local")}

    def tshelf(*words):
        capsys.readouterr()
        code = cli.main(list(words), env=env, tools=tools, git=real_run)
        out, err = capsys.readouterr()
        return code, out.splitlines(), err.splitlines()

    commits = int(git(folder, "rev-list", "--count", "HEAD").stdout)
    code, out, err = tshelf("run", old_link)
    assert (code, err) == (0, []) and out and out[0].startswith("Already filed:")  # the old note is found, nothing is filed twice
    assert int(git(folder, "rev-list", "--count", "HEAD").stdout) == commits and ytdlp_calls() != []  # (the fake did look it up)
    code, out, err = tshelf("run", new_link)
    assert (code, err) == (0, []) and out == ["Filed: A talk (YouTube)"]
    (rel,) = [name for name in git(folder, "show", "--name-only", "--format=", "HEAD").stdout.split()]
    assert rel.startswith("youtube/") and rel.endswith("-MUtwo.md") and rel != old_rel
    assert int(git(folder, "rev-list", "--count", "HEAD").stdout) == commits + 1 and check_file(folder, rel) == []
    assert sorted(path.relative_to(folder).as_posix() for path in folder.glob("youtube/*.md")) == sorted([old_rel, rel])

    # It backs up: only the new note is going out (the old record was found), and the record is kept under the same ref.
    going = []
    pushed = push_backup(kept, on_sending=going.append)
    assert pushed.state == "pushed" and pushed.ahead == 0
    assert going == [1]  # a record the renamed code could not find would have counted both notes
    assert git(folder, "rev-parse", old_ref(address)).stdout == git(folder, "rev-parse", "main").stdout
    assert git(bare, "rev-parse", "main").stdout == git(folder, "rev-parse", "main").stdout

    # The captions folder and the engine folder, each carrying the old marker, are still the tool's own.
    assert captions_store.caption_file(home, 7) == home / "captions" / "7.srt"
    srt = tmp_path / "next.srt"
    srt.write_bytes(b"1\n00:00:00,000 --> 00:00:01,000\nMade-up.\n")
    assert captions_store.keep_captions(home, 8, srt) == "kept" and captions_store.caption_file(home, 8) is not None
    assert engine_setup.is_ours(home / "engine")


# ---- test_the_working_folder_is_the_new_name --------------------------------------------------------------------

def test_the_working_folder_is_the_new_name(tmp_path):
    assert settings.home_dir({"LOCALAPPDATA": r"C:\MU"}) == Path(r"C:\MU") / "transcript-shelf"
    assert settings.home_dir({"LOCALAPPDATA": r"C:\MU", "TRANSCRIPT_SHELF_HOME": r"D:\elsewhere"}) == Path(r"D:\elsewhere")
    # The old variable and the old folder name mean nothing now (no migration: the old folder moves by hand).
    assert settings.home_dir({"LOCALAPPDATA": r"C:\MU", "STUDY_TRANSCRIBER_HOME": r"D:\old"}) == Path(r"C:\MU") / "transcript-shelf"
    assert Path(r"C:\MU") / "study-transcriber" != settings.home_dir({"LOCALAPPDATA": r"C:\MU"})
    # The engine's device word travels under the new variable name, in both places that set it and the helper that reads it.
    helper = (PACKAGE / "engine_helper.py").read_text(encoding="utf-8")
    assert 'DEVICE_VARIABLE = "TRANSCRIPT_SHELF_DEVICE"' in helper
    for module in ("captions.py", "engine_setup.py"):
        text = (PACKAGE / module).read_text(encoding="utf-8")
        assert '["TRANSCRIPT_SHELF_DEVICE"] = device' in text
        assert "STUDY_TRANSCRIBER" not in text
    # The uninstall's clean-up finds the new folder by default, and the installer's smoke check plants and looks in it.
    appdata = tmp_path / "appdata"
    (appdata / "transcript-shelf").mkdir(parents=True)
    assert settings.home_dir({"LOCALAPPDATA": str(appdata)}) == appdata / "transcript-shelf"
    smoke = (PACKAGING / "installer_smoke.ps1").read_text(encoding="utf-8")
    assert "'transcript-shelf'" in smoke and "'study-transcriber'" not in smoke


# ---- test_the_key_target_is_the_new_name_and_tests_never_touch_it ------------------------------------------------------

def test_the_key_target_is_the_new_name_and_tests_never_touch_it(credential_target):
    assert credential.PRODUCTION_TARGET == "transcript-shelf/inbox-key"
    assert fake_credential.PRODUCTION_TARGET == credential.PRODUCTION_TARGET
    assert fake_credential.OLD_PRODUCTION_TARGET == OLD_KEY_TARGET
    # Review finding 15: the lock that serialises the tests' use of the one Credential Manager keeps its old name, so a
    # checkout from before the rename and this one still take turns.
    assert fake_credential.LOCK_NAME == "Local\\study-transcriber-tests-real-credential-store"
    assert credential_target.startswith("transcript-shelf/test-")  # the fixture's per-test name
    assert credential_target != credential.PRODUCTION_TARGET and credential.target() == credential_target
    assert credential._USER_NAME == "transcript-shelf"
    # The laptop key an older build saved is under the old target until it is moved by hand: the tests' guard refuses that
    # name as firmly as the new one, even when a test is allowed to use "the real store".
    seen = []
    stub = types.SimpleNamespace(_write=lambda name, buffer: seen.append(("w", name)) or True,
                                 _read=lambda name, with_secret=True: seen.append(("r", name)),
                                 _delete=lambda name: seen.append(("d", name)) or True)
    guard = fake_credential.BackendGuard(stub)
    for never in (credential.PRODUCTION_TARGET, OLD_KEY_TARGET):
        guard.allowed = never  # whatever is asked, these two are never let through
        for call in (lambda: stub._write(never, b""), lambda: stub._read(never), lambda: stub._delete(never)):
            with pytest.raises(fake_credential.RealBackendRefused):
                call()
    assert seen == [] and len(guard.refused) == 6  # refused, recorded, and nothing reached the store
    mine = f"transcript-shelf/test-{uuid.uuid4().hex}"
    guard.allowed = mine
    stub._write(mine, b"")
    assert seen == [("w", mine)]
    # The uninstall names the new target in the words it shows.
    assert "transcript-shelf/inbox-key" in uninstall.STILL_RUNNING + uninstall.STOPPED_RUNNING + uninstall.COULD_NOT_RUN


# ---- test_no_old_name_is_shown ----------------------------------------------------------------------------------------

def shown_files() -> list[Path]:
    return sorted([*PACKAGE.glob("*.py"), *(PACKAGING / name for name in ("installer_art.py", "version_info.py", "smoke_note.py",
                                                                              "cli_entry.py", "bundle_files.py"))])


def test_no_old_name_is_shown(tmp_path, qtbot, qapp):
    """Every string the app's own modules hold (the window, tray, notifications, Settings, setup, the board, the phone pages,
    the uninstall's boxes), the installer's pages and pictures, the scaffold's files, the phone shortcut and the docs: none
    carries the old name outside the exact allow-list above."""
    found: dict[str, list[str]] = {}
    counted = 0
    for path in shown_files():
        for text in shown_strings(path):
            counted += 1
            if old_names_in(text):
                found.setdefault(path.name, []).append(text[:80])
    assert counted > 3000  # the modules were read (a count of zero would pass for any rule)
    assert found == {}

    files = [*sorted((PACKAGE / "scaffold").glob("*")), PACKAGE / "phone" / "send-to-transcriber.json",
             PACKAGE / "phone" / "send-to-transcript-shelf.json", ROOT / "README.md", ROOT / "CHANGELOG.md", ROOT / ".env.example",
             *sorted((ROOT / "docs").glob("*.md")), ISS, PACKAGING / "build.ps1", PACKAGING / "installer_smoke.ps1",
             PACKAGING / "transcriber.spec", ROOT / ".github" / "workflows" / "ci.yml", ROOT / "pyproject.toml"]
    read = [path for path in files if path.is_file()]
    assert len(read) >= 20 and PACKAGE / "phone" / "send-to-transcript-shelf.json" in read and not (PACKAGE / "phone" / "send-to-transcriber.json").exists()
    in_files = {}
    for path in read:
        text = path.read_text(encoding="utf-8")
        hits = old_names_in(text)
        if hits:
            in_files[path.name] = sorted(set(hits))
    assert in_files == {}

    # What is on screen: the window, and the tray's tip and menu.
    theme.apply(qapp, "dark")
    window = MainWindow(MemoryLine(), ProgressBox(), [], False, lambda target: None, tmp_path / "home", tmp_path / "transcripts")
    qtbot.addWidget(window)
    window.show()
    tray = TrayIcon()
    on_screen = [window.windowTitle(), tray.toolTip(), *(action.text() for action in tray.contextMenu().actions())]
    for widget in window.findChildren(QLabel):
        on_screen += [widget.text(), widget.toolTip(), widget.accessibleName()]
    for widget in [*window.findChildren(QAbstractButton), *window.findChildren(QLineEdit)]:
        on_screen += [widget.text() if isinstance(widget, QAbstractButton) else widget.placeholderText(), widget.toolTip(),
                      widget.accessibleName()]
    assert on_screen[0] == "Transcript Shelf" and tray.toolTip().startswith("Transcript Shelf: ")
    assert len([text for text in on_screen if text]) > 15
    assert [text for text in on_screen if old_names_in(text)] == []

    # And the installer's own pages: the Start menu and desktop entries, the launch line, the names Windows lists.
    pages = "\n".join(line for line in iss_lines() if not line.lstrip().startswith(";"))
    assert "Transcript Shelf" in pages and old_names_in(pages) == []


# ---- test_the_installer_identity_is_new ---------------------------------------------------------------------------------

def test_the_installer_identity_is_new():
    setup = directives("Setup")
    assert setup["AppId"] == NEW_APP_ID != OLD_APP_ID  # a new id: the old install is a different app, never upgraded in place
    assert setup["AppName"] == "Transcript Shelf"
    assert setup["DefaultDirName"] == r"{localappdata}\Programs\Transcript Shelf"
    assert setup["UninstallDisplayName"] == "Transcript Shelf"
    assert setup["UninstallDisplayIcon"] == r"{app}\TranscriptShelf.exe"
    assert setup["OutputBaseFilename"] == "TranscriptShelf-Setup-{#AppVersion}"
    icons = section_entries("Icons")
    assert sorted(line.split(";")[0] for line in icons) == [r'Name: "{autodesktop}\Transcript Shelf"',
                                                            r'Name: "{autoprograms}\Transcript Shelf"']
    assert all(r'Filename: "{app}\TranscriptShelf.exe"' in line for line in icons)
    (launch,) = section_entries("Run")
    assert r'Filename: "{app}\TranscriptShelf.exe"' in launch and "{cm:LaunchProgram,Transcript Shelf}" in launch
    (cleanup,) = section_entries("UninstallRun")
    assert r'Filename: "{app}\TranscriptShelf.exe"' in cleanup and 'RunOnceId: "TranscriptShelfCleanup"' in cleanup
    # The built programs, the bundle folder, the setup file and the version resource carry the same names.
    spec = (PACKAGING / "transcriber.spec").read_text(encoding="utf-8")
    assert spec.count("name='TranscriptShelf'") == 2 and spec.count("name='tshelf'") == 1  # the window, the folder, the command
    build = (PACKAGING / "build.ps1").read_text(encoding="utf-8")
    assert "'TranscriptShelf.exe', 'tshelf.exe'" in build and '"TranscriptShelf-Setup-$AppVersion.exe"' in build
    assert "(Join-Path $Bundle 'tshelf.exe')" in build and "'TranscriptShelf'" in build  # the bundle folder
    import tomllib

    scripts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    assert scripts == {"tshelf": "transcript_shelf.cli:main"}
    info = (PACKAGING / "version_info.py").read_text(encoding="utf-8")
    assert 'NAME = "Transcript Shelf"' in info and 'DESCRIPTION = "Transcript Shelf: ' in info
    assert net.USER_AGENT.startswith("transcript-shelf/")
    assert (PACKAGE / "phone" / "send-to-transcript-shelf.json").is_file()


# ---- test_the_old_and_new_apps_never_share_a_lock ------------------------------------------------------------------------

def test_the_old_and_new_apps_never_share_a_lock(tmp_path, monkeypatch):
    """An old build and a renamed one on the same laptop must not see each other: not through the mutex the installer looks
    for, not through the pipe a second launch asks, and not through the working folder's lock file."""
    assert mutex.APP_MUTEX == "transcript-shelf-running" != "study-transcriber-running"
    assert instance.server_name().startswith("transcript-shelf-S-1-5-")
    assert not instance.server_name().startswith("study-transcriber-")
    other_folder = settings.home_dir({"LOCALAPPDATA": r"C:\MU"})
    assert other_folder != Path(r"C:\MU") / "study-transcriber"  # a lock file is per working folder

    # In Windows itself: a mutex held under the old name does not make the new name exist, and the other way round.
    unique = uuid.uuid4().hex  # one suffix for both, so the product prefix is the only difference (and a real app is never touched)
    old_name = f"study-transcriber-running-{unique}"
    new_name = f"{mutex.APP_MUTEX}-{unique}"
    first = mutex.create_mutex(old_name)
    assert first
    try:
        from test_packaging import open_mutex

        assert open_mutex(new_name) is None and open_mutex(old_name) is not None
        second = mutex.create_mutex(new_name)
        assert second
        try:
            assert open_mutex(new_name) is not None
        finally:
            mutex.close_mutex(second)
    finally:
        mutex.close_mutex(first)

    # The installer is told the new name by the build, and no other lock or pipe name in the code carries the old prefix.
    seen = []
    for path in PACKAGE.glob("*.py"):
        for text in shown_strings(path):
            if re.search(r"study-transcriber-(running|test|tests|S-1)", text) or text == "study-transcriber-":
                seen.append((path.name, text))
    assert seen == []
    assert re.search(r'"transcript-shelf-"\s*\+', (PACKAGE / "instance.py").read_text(encoding="utf-8"))


# ---- review fixes: the command word, and no real profile path in tracked files ---------------------------------------------

def tracked_text_files() -> list[Path]:
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True).stdout.decode("utf-8")
    suffixes = {".py", ".md", ".ps1", ".iss", ".spec", ".yml", ".toml", ".json", ".txt", ".in", ".example"}
    return [ROOT / name for name in listed.split("\0") if name and Path(name).suffix in suffixes
            and not name.startswith(("docs/design/", "tests/data/"))]


def test_the_command_word_is_never_glued_to_the_next_word(git_isolated):
    """Review finding 18: a replacement once left ``tshelfadd`` and ``tshelf--cleanup`` in the command's own documentation. The
    command word is never followed straight by a letter or by two dashes."""
    glued = re.compile(r"(?<![A-Za-z])tshelf(?=[A-Za-z]|--)")
    found = {}
    files = tracked_text_files()
    assert len(files) > 100  # the whole project was read
    for path in files:
        if path.name == "test_rename.py":
            continue  # (this file spells the glued forms to prove they are caught)
        text = path.read_text(encoding="utf-8")
        hits = [text[match.start():match.end() + 8] for match in glued.finditer(text)]
        if hits:
            found[path.relative_to(ROOT).as_posix()] = hits
    assert found == {}
    for glued_form in ("tshelfadd", "``tshelfrun``", "tshelf--cleanup", "tshelfcheck <rel>"):  # the check does fire
        assert glued.search(glued_form), glued_form
    for fine in ("tshelf add", "`tshelf`", "tshelf.exe", "'tshelf'", "tshelf -h", "TranscriptShelf.exe", "tshelf run"):
        assert not glued.search(fine), fine


OLD_PACKAGE = re.compile(r"study_transcriber|name = \"study-transcriber\"")


def test_no_old_package_name_is_left(git_isolated):
    """Task 0e: the code's own name is ``transcript_shelf`` (the project ``transcript-shelf``) in every tracked file but the
    dated design notes, the 0.2.0 library fixture and this file, which spells the old name to prove the checks fire."""
    found = {}
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True).stdout.decode("utf-8")
    names = [name for name in listed.split("\0") if name and not name.startswith(("docs/design/", "tests/data/"))]
    read = []
    for name in names:  # every tracked file whatever its type (a site's _headers, .gitignore), binaries left out
        data = (ROOT / name).read_bytes()
        if b"\0" in data:
            continue
        read.append(name)
        if name != "tests/test_rename.py":
            hits = OLD_PACKAGE.findall(data.decode("utf-8", errors="replace"))
            if hits:
                found[name] = len(hits)
    assert found == {}
    for must in ("pyproject.toml", ".github/workflows/ci.yml", "packaging/transcriber.spec", ".gitattributes", ".gitignore",
                 "src/transcript_shelf/resources.py"):
        assert must in read, must  # the walk did read the files that name the package
    old = ROOT / "src" / "study_transcriber"
    # Only a leftover Python cache may remain there (git leaves untracked folders when a branch switch removes files).
    assert not [p for p in old.rglob("*") if p.is_file() and p.suffix != ".pyc"] if old.exists() else True
    assert (ROOT / "src" / "transcript_shelf" / "__init__.py").is_file()
    assert OLD_PACKAGE.search("python -m study_transcriber") and OLD_PACKAGE.search('name = "study-transcriber"')
    assert not OLD_PACKAGE.search("python -m transcript_shelf") and not OLD_PACKAGE.search(".study-transcriber-repo")


# The old repository's exact name: not followed by a letter, digit, "-" or "_" (so ".../study-transcriber-inbox", a different
# repository, passes; ".../study-transcriber/releases", ".../study-transcriber.git" and one at a line's end or before a quote fail).
OLD_REPOSITORY = re.compile(r"(?:sumguywhowantstobuild|<owner>)/study-transcriber(?![A-Za-z0-9_-])")


def test_the_releases_path_and_guide_address_name_the_renamed_repository(git_isolated):
    """Task 0f: the repository is ``sumguywhowantstobuild/transcript-shelf``; the app's version check and the phone guide's
    link name it, and no tracked file but this one (and the dated notes and the 0.2.0 fixture) still holds the old address."""
    assert net.RELEASES_PATH == "/repos/sumguywhowantstobuild/transcript-shelf/releases/latest"
    assert phone_screen.GUIDE_ADDRESS == "https://github.com/sumguywhowantstobuild/transcript-shelf/blob/main/docs/PHONE.md"
    found = {}
    read = []
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=True).stdout.decode("utf-8")
    names = [name for name in listed.split("\0") if name and not name.startswith(("docs/design/", "tests/data/"))]
    for name in names:
        data = (ROOT / name).read_bytes()
        if b"\0" in data:
            continue
        read.append(name)
        if name != "tests/test_rename.py":
            hits = OLD_REPOSITORY.findall(data.decode("utf-8", errors="replace"))
            if hits:
                found[name] = len(hits)
    assert found == {}
    for must in ("src/transcript_shelf/net.py", "src/transcript_shelf/phone_screen.py", "docs/SETUP.md", "tests/test_net.py",
                 "tests/test_phone_screen.py"):
        assert must in read, must  # the walk did read the files that name the repository
    assert len(read) > 50  # a walk that read nothing must not pass
    assert OLD_REPOSITORY.search("https://github.com/sumguywhowantstobuild/study-transcriber/releases")
    assert OLD_REPOSITORY.search("https://github.com/<owner>/study-transcriber/releases")
    assert not OLD_REPOSITORY.search("https://github.com/sumguywhowantstobuild/transcript-shelf/releases")
    assert not OLD_REPOSITORY.search("refs/study-transcriber/pushed/ab")
    for old in ("sumguywhowantstobuild/study-transcriber.git", "https://github.com/sumguywhowantstobuild/study-transcriber",
                "`<owner>/study-transcriber`", '"sumguywhowantstobuild/study-transcriber"', "<owner>/study-transcriber\nnext",
                "/repos/sumguywhowantstobuild/study-transcriber/releases/latest"):
        assert OLD_REPOSITORY.search(old), old  # the exact old name fails whatever follows it but a name character
    for other in ("sumguywhowantstobuild/study-transcriber-inbox", "<owner>/study-transcriber_x",
                  "sumguywhowantstobuild/study-transcriber2"):
        assert not OLD_REPOSITORY.search(other), other  # a different repository is not the old one


RELEASES_PAGE = re.compile(r"https://github\.com/sumguywhowantstobuild/transcript-shelf/releases(?![A-Za-z0-9/_.-])")
CI_TRUST = re.compile(r"\bCI\b|built it yourself|continuous integration|workflow run|build artifact", re.IGNORECASE)


def installer_section_problems(section: str) -> list[str]:
    """What is wrong with the guide's "Installing from the installer" text (a list, empty when it is right). The address is
    found whatever the Markdown around it (plain text, backticks, a link)."""
    flat = " ".join(section.split())
    wrong = []
    if not RELEASES_PAGE.search(flat):
        wrong.append("the releases page address is missing")
    if "<owner>" in flat:
        wrong.append("a placeholder address")
    if re.search(r"(?i)signing the installer, come with the first release", flat):
        wrong.append("promises a signature")
    if "unsigned" not in flat or "unknown publisher" not in flat:
        wrong.append("the unsigned disclosure is missing")
    if "Get-FileHash" not in flat or "must be the one in the `.sha256` file" not in flat:
        wrong.append("no instruction to compare the Get-FileHash result with the .sha256 value")
    if CI_TRUST.search(flat):
        wrong.append("advice to trust a build from the project's CI")
    if "no installer to download" not in flat or "Installing from source" not in flat:
        wrong.append("no word that there is nothing to download before the first preview, or where to go instead")
    return wrong


def test_the_setup_guide_names_the_real_releases_page_and_does_not_promise_a_signature():
    """Task 0f review findings 2, 3 and (second review) 1, 2: the installer steps give the address a reader can open, say the
    preview is unsigned, tell the reader to compare the hash, and never advise running an installer from a CI run (a pull
    request's build is code nobody approved); before the first preview there is nothing to download."""
    text = (ROOT / "docs" / "SETUP.md").read_text(encoding="utf-8")
    start = text.index("### Installing from the installer")
    section = text[start:text.index("### Installing from source", start)]
    assert installer_section_problems(section) == []
    # The check fires: on the sentence this task replaced, on a formatting change that must still pass, and on lost steps.
    old_sentence = ("1. Download it from `https://github.com/sumguywhowantstobuild/transcript-shelf/releases`. Publishing that hash "
                    "with a release, and signing the installer, come with the first release; until then, treat an installer as "
                    "trusted only if you built it yourself or got it from the project's own CI run.")
    assert "advice to trust a build from the project's CI" in installer_section_problems(old_sentence)
    assert "promises a signature" in installer_section_problems(old_sentence)
    assert len(installer_section_problems("")) == 4  # an empty text is wrong in the four ways that need something present
    as_link = section.replace("(`https://github.com/sumguywhowantstobuild/transcript-shelf/releases`)",
                              "([releases](https://github.com/sumguywhowantstobuild/transcript-shelf/releases))")
    assert as_link != section and installer_section_problems(as_link) == []
    no_compare = section.replace("must be the one in the `.sha256` file", "is fine")
    assert no_compare != section and installer_section_problems(no_compare) != []


def test_no_tracked_file_names_a_real_windows_profile(git_isolated):
    """Review finding 10: made-up profiles only (``C:\\Users\\MU-user``); the real account's folder is not in public files."""
    real = re.compile(r"Users[\\/]+" + "Ar" + "iel" + r"\b")  # (the name is split so this file does not hold it either)
    found = {path.relative_to(ROOT).as_posix(): [m.group(0) for m in real.finditer(path.read_text(encoding="utf-8"))]
             for path in tracked_text_files() if real.search(path.read_text(encoding="utf-8"))}
    assert found == {}
    assert real.search("C:" + chr(92) + "Users" + chr(92) + "Ar" + "iel" + chr(92) + "x") and not real.search(r"C:\Users\MU-user")


def test_the_dated_installer_checks_in_the_setup_guide_say_they_are_of_the_earlier_build():
    """Review finding 17: the November and 1 December installer checks predate the rename, so the guide says so and does not
    let them stand for the renamed installer; the renamed build's own record is marked not yet recorded."""
    text = " ".join((ROOT / "docs" / "SETUP.md").read_text(encoding="utf-8").split())
    assert "Passed, on the earlier build (before it was renamed Transcript Shelf on 2026-12-03" in text
    assert "The renamed build: not yet" in text and "the renamed installer's own run is not yet recorded" in text
    assert "Passed: installer, 2026-11-28" not in text
