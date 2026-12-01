"""The uninstall's clean-up (Task 19, half A): ``uninstall.cleanup``, ``uninstall.main`` and ``transcriber --cleanup``.

Safety: nothing here may reach the real working folder, settings, engine or laptop key. Every folder is made under pytest's
``tmp_path``, the autouse fixture below points ``STUDY_TRANSCRIBER_HOME`` and ``%TEMP%`` at it for every test (so even a
call to ``main`` with no folder given cannot find ``%LOCALAPPDATA%\\study-transcriber``), the laptop key is the per-test
target ``tests/conftest.py`` swaps in (kept in memory), and the message box is always replaced (never shown).
"""

import ctypes
import dataclasses
import os
import sys
from pathlib import Path

import pytest
from test_cleanup import make_junction

from study_transcriber import cli, commit, credential, lock, uninstall
from study_transcriber.captions_store import CAPTIONS_DIR
from study_transcriber.engine_setup import MANIFEST, OWNED_MARKER
from study_transcriber.settings import Settings, SettingsError

WINDOWS = sys.platform == "win32"


@pytest.fixture(autouse=True)
def never_the_real_folder(tmp_path, monkeypatch):
    """Whatever a test does, ``%LOCALAPPDATA%\\study-transcriber`` and the real ``%TEMP%`` are out of its reach."""
    monkeypatch.setenv("STUDY_TRANSCRIBER_HOME", str(tmp_path / "home"))
    (tmp_path / "temp").mkdir()
    monkeypatch.setenv("TEMP", str(tmp_path / "temp"))
    monkeypatch.setenv("TMP", str(tmp_path / "temp"))
    assert credential.target() != credential.PRODUCTION_TARGET  # the key is the per-test one (conftest)


@pytest.fixture(autouse=True)
def retries(monkeypatch):
    """The Retry/Cancel box is always replaced (a real one would wait for a click): each call records its text and takes
    the next answer a test put in ``answers`` (True is Retry), Cancel once they run out."""

    class Asked:
        texts: list[str] = []
        answers: list[bool] = []

    asked = Asked()
    asked.texts, asked.answers = [], []
    asked.real = uninstall._retry_box  # the real one, for the tests of the box itself (with a fake user32)

    def fake(text):
        asked.texts.append(text)
        return asked.answers.pop(0) if asked.answers else False

    monkeypatch.setattr(uninstall, "_retry_box", fake)
    return asked


@pytest.fixture
def boxes(monkeypatch):
    """The message box is replaced: every text it was asked to show, none of them shown."""
    shown: list[str] = []
    monkeypatch.setattr(uninstall, "_message_box", shown.append)
    return shown


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    return path


# ---- what the tool makes, and what is not its --------------------------------------------------------------------------

def write(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def mark(folder: Path) -> None:
    write(folder / OWNED_MARKER, "Made by the study-transcriber engine setup. Safe to delete.\n")


def make_engine(folder: Path, marked: bool = True) -> Path:
    """An engine's files; ``marked`` adds the ownership marker the engine setup leaves on every engine it installs."""
    write(folder / MANIFEST, "{}")
    write(folder / "python" / "python.exe", "not a program")
    write(folder / "model" / "weights.bin", "weights")
    if marked:
        mark(folder)
    return folder


def tool_files(home: Path) -> list[Path]:
    """Every file and folder the tool makes in the working folder, named, each with something in it."""
    made = [write(home / name) for name in ("settings.env", "line.db", "line.db-wal", "line.db-shm", "tool.lock",
                                            "tool.lock.command", "commit-failure.log", "yt-dlp.exe")]
    run = write(home / "runs" / "1-20261119-100000" / "audio.mp3")
    engine = make_engine(home / "engine")
    for staging in ("engine.new", "engine.old"):
        make_engine(home / staging)
        mark(home / staging)
    captions = home / CAPTIONS_DIR
    mark(captions)
    srt = [write(captions / "1.srt"), write(captions / "22.srt")]
    return [*made, home / "runs", run, engine, home / "engine.new", home / "engine.old", captions, *srt]


def make_repo(folder: Path) -> Path:
    """A transcripts repo: a git folder, the repo's marker and a note, so it holds work that must survive."""
    write(folder / ".git" / "HEAD", "ref: refs/heads/main\n")
    write(folder / ".study-transcriber-repo", "marker\n")
    write(folder / "youtube" / "2026-11-19-a-talk-abc.md", "a note")
    return folder


def settings_for(home: Path, *, engine: Path | None = None, transcripts: Path | None = None) -> Settings:
    return Settings(transcripts=transcripts or home.parent / "elsewhere" / "transcripts", transcripts_remote="",
                    engine=engine or home / "engine", ytdlp=home / "yt-dlp.exe", word_list="words", home=home)


def no_settings() -> Settings | None:
    return None


def run_cleanup(home: Path, settings: Settings | None = None) -> uninstall.CleanupReport:
    return uninstall.cleanup(home, lambda: settings)


def key_is_stored() -> bool:
    return credential.exists()


# ---- cleanup -----------------------------------------------------------------------------------------------------------

def test_cleanup_deletes_key_engine_and_tool_files(home, canary):
    credential.save(canary)
    made = tool_files(home)
    assert key_is_stored() and len(made) >= 15 and all(path.exists() for path in made)  # something to delete, or this proves nothing
    report = run_cleanup(home, settings_for(home))
    assert report.key_removed is True and not key_is_stored()
    assert [path for path in made if path.exists()] == []
    assert not home.exists()  # the working folder is empty now, so it goes too
    assert report.kept == () and report.failed == ()
    for path in (home / "settings.env", home / "line.db", home / "engine", home / "runs", home / "engine.new", home, home / "captions" / "22.srt"):
        assert path in report.removed
    assert canary not in repr(report)


def test_cleanup_removes_the_names_carried_from_earlier_tasks(home):
    write(home / "tool.lock.command")
    write(home / "commit-failure.log")
    write(home / "keep-me.txt")
    report = run_cleanup(home)
    assert not (home / "tool.lock.command").exists() and not (home / "commit-failure.log").exists()
    assert (home / "keep-me.txt").exists() and report.kept == (home / "keep-me.txt",)
    # the names are typed once here and read from the code that writes them, so the two cannot drift apart
    assert lock.COMMAND_MARK == "tool.lock.command" and commit._LOG_NAME == "commit-failure.log"
    assert set(uninstall.TOOL_FILES) >= {lock.COMMAND_MARK, commit._LOG_NAME, "settings.env", "line.db", "tool.lock",
                                         "yt-dlp.exe"}


def test_cleanup_removes_the_key_even_when_there_is_no_working_folder(tmp_path, canary):
    credential.save(canary)
    report = run_cleanup(tmp_path / "never-made")
    assert report.key_removed is True and not key_is_stored()
    assert report.removed == () and report.kept == () and report.failed == ()


def test_cleanup_with_no_key_says_so(home):
    write(home / "settings.env")
    assert not key_is_stored()
    assert run_cleanup(home).key_removed is False


def test_cleanup_keeps_transcripts_inside_home(home):
    tool_files(home)
    repo = make_repo(home / "transcripts")
    report = run_cleanup(home, settings_for(home, transcripts=repo))
    assert (repo / "youtube" / "2026-11-19-a-talk-abc.md").read_text() == "a note"
    assert (repo / ".git" / "HEAD").exists() and (repo / ".study-transcriber-repo").exists()
    assert report.kept == (repo,)
    assert home.exists() and not (home / "settings.env").exists()  # the tool's own files still went


def test_cleanup_with_unreadable_settings_keeps_a_repo_inside_home(home):
    tool_files(home)
    repo = make_repo(home / "my notes")
    report = run_cleanup(home, None)
    assert (repo / "youtube" / "2026-11-19-a-talk-abc.md").exists() and (repo / ".git" / "HEAD").exists()
    assert report.kept == (repo,)
    assert not (home / "engine").exists()  # the default engine location is still considered


def test_cleanup_when_reading_the_settings_fails_is_the_same_as_unreadable(home):
    tool_files(home)
    repo = make_repo(home / "transcripts")

    def broken():
        raise SettingsError("settings.env could not be read")

    report = uninstall.cleanup(home, broken)
    assert (repo / ".git" / "HEAD").exists() and report.kept == (repo,)
    assert not (home / "settings.env").exists()


def test_cleanup_leaves_unknown_folders(home):
    tool_files(home)
    folder = write(home / "projects" / "notes.md").parent
    strange = write(home / "runs-old" / "a.txt").parent  # nearly a name of ours, and not one
    loose = write(home / "settings.env.bak")
    report = run_cleanup(home, settings_for(home))
    assert (folder / "notes.md").exists() and (strange / "a.txt").exists() and loose.exists()
    assert set(report.kept) == {folder, strange, loose}
    assert home.exists()


def test_cleanup_skips_engine_without_manifest(home, tmp_path):
    sentinel = write(home / "engine" / "model" / "sentinel.txt")
    elsewhere = write(tmp_path / "engines" / "mine" / "sentinel.txt").parent
    report = run_cleanup(home, settings_for(home, engine=elsewhere))
    assert sentinel.exists() and (elsewhere / "sentinel.txt").exists()
    assert home / "engine" in report.kept and elsewhere in report.kept
    assert report.removed == ()


def test_cleanup_removes_an_engine_elsewhere_only_with_its_manifest(home, tmp_path):
    engine = make_engine(tmp_path / "disk2" / "speech-engine")
    other = write(tmp_path / "disk2" / "other" / "x.txt")
    report = run_cleanup(home, settings_for(home, engine=engine))
    assert not engine.exists() and other.exists()
    assert engine in report.removed and report.kept == ()
    assert (tmp_path / "disk2").exists()  # only the engine folder, never its parent


def test_an_engine_setting_naming_a_folder_with_only_a_copied_manifest_keeps_it(home, tmp_path):
    mine = make_engine(tmp_path / "Documents" / "my-project", marked=False)  # an engine.json with nothing else of ours
    write(mine / "thesis.docx")
    report = run_cleanup(home, settings_for(home, engine=mine))
    assert (mine / "thesis.docx").exists() and (mine / MANIFEST).exists() and mine in report.kept


def test_cleanup_skips_unmarked_staging_folders(home, tmp_path):
    for staging in ("engine.new", "engine.old"):
        make_engine(home / staging, marked=False)  # an engine's files, but no ownership marker
    elsewhere = make_engine(tmp_path / "disk2" / "eng")
    make_engine(tmp_path / "disk2" / "eng.new", marked=False)
    report = run_cleanup(home, settings_for(home, engine=elsewhere))
    for folder in (home / "engine.new", home / "engine.old", tmp_path / "disk2" / "eng.new"):
        assert (folder / MANIFEST).exists() and folder in report.kept
    assert not elsewhere.exists()


def test_cleanup_removes_marked_staging_folders_beside_an_engine_elsewhere(home, tmp_path):
    elsewhere = make_engine(tmp_path / "disk2" / "eng")
    for suffix in (".new", ".old"):
        staging = make_engine(tmp_path / "disk2" / f"eng{suffix}")
        mark(staging)
    report = run_cleanup(home, settings_for(home, engine=elsewhere))
    assert report.kept == () and not (tmp_path / "disk2" / "eng.new").exists() and not (tmp_path / "disk2" / "eng.old").exists()


def test_a_marker_that_is_a_folder_is_not_a_marker(home):
    staging = make_engine(home / "engine.new", marked=False)
    (staging / OWNED_MARKER).mkdir()
    report = run_cleanup(home)
    assert (staging / MANIFEST).exists() and staging in report.kept


@pytest.mark.parametrize("where", ["home", "above home", "transcripts"])
def test_an_engine_setting_that_would_take_the_working_folder_or_the_notes_with_it_is_kept(home, tmp_path, where):
    repo = make_repo(tmp_path / "work" / "transcripts")
    engine = {"home": home, "above home": home.parent, "transcripts": repo}[where]
    write(engine / MANIFEST, "{}")  # an engine's manifest and marker are there, so only the guard stands between the
    mark(engine)  # folder and the delete
    write(home / "line.db")
    report = run_cleanup(home, settings_for(home, engine=engine, transcripts=repo))
    assert (engine / MANIFEST).exists() and (repo / ".git" / "HEAD").exists() and (home / "line.db").exists() is False
    assert engine in report.kept


def test_a_repo_inside_the_runs_folder_is_kept_with_it(home):
    repo = make_repo(home / "runs" / "notes")
    report = run_cleanup(home, settings_for(home, transcripts=repo))
    assert (repo / ".git" / "HEAD").exists() and home / "runs" in report.kept


def test_cleanup_never_follows_junction(home, tmp_path):
    outside = write(tmp_path / "precious" / "sentinel.txt").parent
    make_engine(outside / "engine-inside")  # a manifest behind the link must not make the link an engine
    write(outside / OWNED_MARKER)
    write(outside / "engine.json")
    # inside runs: removed as a link, the folder it leads to untouched
    write(home / "runs" / "keep.txt")
    make_junction(home / "runs" / "link", outside)
    # links where the tool wants a real folder: looked at, never entered, kept and reported
    make_junction(home / "engine", outside)
    make_junction(home / "engine.new", outside)
    make_junction(home / "engine.old", outside)
    make_junction(home / CAPTIONS_DIR, outside)
    # a link with a name that is not the tool's: kept as it is
    make_junction(home / "projects", outside)
    report = run_cleanup(home, settings_for(home))
    assert (outside / "sentinel.txt").read_text() == "x" and (outside / "engine.json").exists()
    assert (outside / "engine-inside" / MANIFEST).exists() and (outside / OWNED_MARKER).exists()
    assert not (home / "runs").exists()
    for kept in ("engine", "engine.new", "engine.old", CAPTIONS_DIR, "projects"):
        assert os.path.lexists(home / kept) and home / kept in report.kept
    assert report.failed == ()


def test_a_named_junction_is_removed_as_a_link_and_its_target_survives(home, tmp_path):
    outside = write(tmp_path / "precious" / "sentinel.txt").parent
    make_junction(home / "runs", outside)
    captions = home / CAPTIONS_DIR
    mark(captions)
    make_junction(captions / "5.srt", outside)  # named like one of ours: the link goes, never the folder behind it
    report = run_cleanup(home)
    assert (outside / "sentinel.txt").exists()
    assert not os.path.lexists(home / "runs") and not os.path.lexists(captions) and home / "runs" in report.removed


def test_a_working_folder_that_is_itself_a_junction_is_left_alone(tmp_path, canary):
    outside = write(tmp_path / "precious" / "settings.env").parent
    write(outside / "line.db")
    make_junction(tmp_path / "linked-home", outside)
    credential.save(canary)
    report = run_cleanup(tmp_path / "linked-home")
    assert (outside / "settings.env").exists() and (outside / "line.db").exists()
    assert tmp_path / "linked-home" in report.kept and report.key_removed is True


def test_cleanup_captions_only_with_marker_and_keeps_unknown_files(home):
    captions = home / CAPTIONS_DIR
    mark(captions)
    write(captions / "7.srt")
    write(captions / "123.srt")
    mine = write(captions / "notes.txt")  # someone's file: kept
    temp = write(captions / "7.srt.tmp-0123456789abcdeg")  # a near miss of the store's temporary name: not ours
    sub = write(captions / "sub" / "8.srt").parent  # nor is a folder, whatever it holds
    odd = write(captions / "٣.srt")  # an Arabic-Indic digit is not one of ours
    report = run_cleanup(home)
    assert not (captions / "7.srt").exists() and not (captions / "123.srt").exists() and not (captions / OWNED_MARKER).exists()
    assert all(path.exists() for path in (mine, temp, sub / "8.srt", odd))
    assert set(report.kept) == {mine, temp, sub, odd}
    assert captions.exists()  # not empty, so it stays


def test_many_odd_caption_names_only_ever_lose_the_ones_that_are_digits_and_dot_srt(home):
    import random
    import time

    rng = random.Random(20261127)
    pieces = ["0", "7", "42", ".", "srt", "SRT", ".srt", "-", " ", "٣", "²", "a", "~", ".tmp-", "1.srt"]
    names = {"".join(rng.choice(pieces) for _ in range(rng.randint(1, 5))) for _ in range(400)}
    names |= {"1.srt", "20.srt", "999999999999999999999999.srt", " 1.srt", "1.srt.srt", "1_000.srt"}
    # Windows will not keep a name that ends in a dot or a space, and ignores capital letters in names: one spelling of each
    unique = {name.lower(): name for name in sorted(names) if not name.endswith((" ", "."))}
    names = set(unique.values())
    captions = home / CAPTIONS_DIR
    mark(captions)
    made = set()
    for name in names:
        try:
            write(captions / name)
        except OSError:
            continue
        made.add(name)
    ours = {name for name in made if name.endswith(".srt") and name[:-4].isascii() and name[:-4].isdigit()}
    assert len(ours) >= 3 and len(made - ours) >= 100  # both sides of the line are exercised
    started = time.perf_counter()
    run_cleanup(home)
    assert time.perf_counter() - started < 20
    assert {entry.name for entry in captions.iterdir()} == made - ours


# ---- the tool's own records and crash leftovers (follow-up) --------------------------------------------------------------

def leftover_names() -> list[str]:
    """Names made as the writers make them, with fresh random parts (``os.getpid`` and ``secrets.token_hex`` as the code
    calls them): the settings, lock mark, conversion record and yt-dlp downloads in the working folder."""
    import secrets

    from study_transcriber import setup_steps

    return [f".settings.env.{os.getpid()}.{secrets.token_hex(6)}.tmp",
            f".{lock.COMMAND_MARK}.{secrets.token_hex(6)}.tmp",
            f".{setup_steps.CONVERSION_RECORD}.{secrets.token_hex(6)}.tmp",
            f"yt-dlp.exe.new-{secrets.token_hex(6)}",
            f"yt-dlp.exe.sums-{secrets.token_hex(6)}"]


def test_cleanup_removes_the_tools_own_records(home, boxes):
    from study_transcriber import setup_steps

    names = ["engine-setup-pip.log", "engine-setup-self-check.log", setup_steps.CONVERSION_RECORD]
    near = ["engine-setup-pip.log.old", "engine-setup.log", "library-conversion.json.bak", "engine-setup-pip.txt"]
    for name in (*names, *near):
        write(home / name)
    report = run_cleanup(home)
    assert [name for name in names if (home / name).exists()] == []
    assert all((home / name).exists() for name in near) and set(report.kept) == {home / name for name in near}
    assert all(home / name in report.removed for name in names)


def test_cleanup_removes_crash_leftovers_by_their_exact_shape_and_keeps_near_misses(home):
    made = leftover_names()
    assert len(made) == 5
    near = [name + ".bak" for name in made] + ["x" + name for name in made] + [name[:-1] for name in made[3:]]
    near += [".settings.env.abc.0123456789ab.tmp",  # a process number that is not digits
             ".settings.env..0123456789ab.tmp", ".settings.env.12.0123456789a.tmp", ".settings.env.12.0123456789abc.tmp",
             ".settings.env.12.0123456789ag.tmp", ".settings.env.12.0123456789AB.tmp",
             ".tool.lock.command.0123456789a.tmp", ".tool.lock.command.0123456789ag.tmp",
             ".library-conversion.json.0123456789AB.tmp", ".library-conversion.json.0123456789ab.temp",
             "yt-dlp.exe.new-", "yt-dlp.exe.new-0123456789a", "yt-dlp.exe.new-0123456789abc", "yt-dlp.exe.new-0123456789AB",
             "yt-dlp.exe.sums-0123456789ag", "yt-dlp.exe.old-0123456789ab", "yt-dlp.exe.sums-٠١٢٣٤٥٦٧٨٩٠١"]
    assert len(set(near)) == len(near) and not set(near) & set(made)
    for name in (*made, *near):
        write(home / name)
    report = run_cleanup(home)
    assert [name for name in made if os.path.lexists(home / name)] == []
    assert all(home / name in report.removed for name in made)
    assert len(near) >= 25 and all((home / name).exists() for name in near)
    assert set(report.kept) == {home / name for name in near}


def test_a_crash_leftover_that_is_a_folder_or_a_link_is_kept(home, tmp_path):
    outside = write(tmp_path / "precious" / "sentinel.txt").parent
    names = leftover_names()
    folder = write(home / names[0] / "inside.txt").parent
    make_junction(home / names[3], outside)
    report = run_cleanup(home)
    assert (folder / "inside.txt").exists() and os.path.lexists(home / names[3]) and (outside / "sentinel.txt").exists()
    assert folder in report.kept and home / names[3] in report.kept


def test_a_tools_record_that_is_a_folder_is_kept(home):
    folder = write(home / "library-conversion.json" / "inside.txt").parent
    report = run_cleanup(home)
    assert (folder / "inside.txt").exists() and report.kept == (folder,)


def test_the_damaged_line_copies_the_downloads_elsewhere_and_unknown_names_stay(home, tmp_path):
    kept = [write(home / name) for name in ("line.db.damaged-20261127-101500", "line.db.damaged-20261127-101500-wal",
                                            "line.db.damaged-20261127-101500-shm")]
    elsewhere = write(tmp_path / "tools" / "yt-dlp.exe.new-0123456789ab")  # beside a YTDLP_PATH that is not in the home
    other = write(home / "something-else.tmp")
    report = run_cleanup(home, settings_for(home))
    assert all(path.exists() for path in (*kept, elsewhere, other))
    assert set(report.kept) == {*kept, other}


def test_caption_temporary_files_go_only_in_a_marked_folder_and_only_by_their_exact_shape(home):
    import secrets

    captions = home / CAPTIONS_DIR
    mark(captions)
    gone = [write(captions / f"{number}.srt.tmp-{secrets.token_hex(8)}") for number in (7, 123)]
    near = [write(captions / name) for name in ("7.srt.tmp-0123456789abcde", "7.srt.tmp-0123456789abcdef0",
                                               "7.srt.tmp-0123456789ABCDEF", "7.srt.tmp-0123456789abcdeg", "7.srt.tmp-",
                                               "srt.tmp-0123456789abcdef", "x7.srt.tmp-0123456789abcdef",
                                               "7.srt.tmp-0123456789abcdef.bak", "٣.srt.tmp-0123456789abcdef",
                                               "7.srt.temp-0123456789abcdef")]
    folder = write(captions / "8.srt.tmp-0123456789abcdef" / "inside.txt").parent  # the exact shape, but a folder
    report = run_cleanup(home)
    assert [path for path in gone if path.exists()] == [] and all(path in report.removed for path in gone)
    assert all(path.exists() for path in near) and (folder / "inside.txt").exists()
    assert set(report.kept) == {*near, folder}
    assert captions.exists()


def test_caption_temporary_files_in_an_unmarked_folder_stay(home):
    import secrets

    leftover = write(home / CAPTIONS_DIR / f"7.srt.tmp-{secrets.token_hex(8)}")
    report = run_cleanup(home)
    assert leftover.exists() and report.kept == (home / CAPTIONS_DIR,)


def test_a_normal_uninstall_with_the_tools_own_leftovers_shows_no_box(home, boxes):
    import secrets

    from study_transcriber import setup_steps

    tool_files(home)
    for name in (*leftover_names(), "engine-setup-pip.log", "engine-setup-self-check.log", setup_steps.CONVERSION_RECORD):
        write(home / name)
    write(home / CAPTIONS_DIR / f"3.srt.tmp-{secrets.token_hex(8)}")
    assert uninstall.main([]) == 0
    assert boxes == [] and not home.exists()


def test_cleanup_removes_captions_folder_when_only_ours_were_in_it(home):
    captions = home / CAPTIONS_DIR
    mark(captions)
    write(captions / "1.srt")
    report = run_cleanup(home)
    assert not captions.exists() and captions in report.removed and report.kept == ()


def test_cleanup_captions_without_marker_is_never_touched(home):
    captions = home / CAPTIONS_DIR
    write(captions / "1.srt")
    report = run_cleanup(home)
    assert (captions / "1.srt").exists() and report.kept == (captions,)


def test_cleanup_report_lists_what_was_kept(home, tmp_path):
    tool_files(home)
    unknown_file = write(home / "notes.txt")
    unknown_folder = write(home / "transcripts" / "a.md").parent
    unmarked = make_engine(home / "engine.older")
    report = run_cleanup(home, settings_for(home))
    assert report.kept
    assert set(report.kept) == {unknown_file, unknown_folder, unmarked}
    assert len(report.removed) >= 10 and report.failed == ()
    assert all(isinstance(path, Path) for path in (*report.removed, *report.kept))
    assert set(report.removed).isdisjoint(report.kept)
    with pytest.raises(dataclasses.FrozenInstanceError):
        report.kept = ()  # type: ignore[misc]


def test_a_file_that_will_not_go_is_reported_as_failed_and_the_rest_still_goes(home):
    tool_files(home)
    with open(home / "line.db", "rb"):  # Windows will not delete a file somebody has open
        report = run_cleanup(home, settings_for(home))
    assert home / "line.db" in report.failed and home / "line.db" not in report.removed
    assert not (home / "settings.env").exists() and not (home / "engine").exists() and not (home / "runs").exists()
    assert home.exists()


def test_a_key_that_will_not_go_is_reported_as_failed(home, monkeypatch):
    write(home / "settings.env")

    def refuse() -> bool:
        raise credential.CredentialError(credential.DELETE_FAILED)

    with monkeypatch.context() as patched:  # undone before the fixture that removes this test's own entry runs
        patched.setattr(credential, "delete", refuse)
        report = run_cleanup(home)
    assert report.key_removed is False and len(report.failed) == 1
    assert credential.target().split("/")[-1] in str(report.failed[0])  # named, so the person can remove it by hand
    assert not (home / "settings.env").exists()


# ---- the review's fix round (2026-11-27) -----------------------------------------------------------------------------

def test_a_library_inside_runs_survives_when_the_settings_cannot_be_read(home):
    repo = make_repo(home / "runs" / "notes")
    write(home / "line.db")
    report = run_cleanup(home, None)
    assert (repo / ".git" / "HEAD").exists() and (repo / "youtube" / "2026-11-19-a-talk-abc.md").exists()
    assert home / "runs" in report.kept and not (home / "line.db").exists()


def test_a_library_found_inside_an_engine_folder_keeps_it(home):
    engine = make_engine(home / "engine")
    write(engine / "deep" / ".study-transcriber-repo", "marker\n")
    report = run_cleanup(home, None)
    assert (engine / MANIFEST).exists() and home / "engine" in report.kept


def test_a_folder_that_cannot_be_looked_through_is_kept(home, monkeypatch):
    write(home / "runs" / "1-20261119-100000" / "audio.mp3")

    def unreadable(path):
        raise PermissionError("no")

    monkeypatch.setattr(uninstall.os, "scandir", unreadable)
    report = run_cleanup(home, None)
    assert (home / "runs" / "1-20261119-100000" / "audio.mp3").exists() and home / "runs" in report.kept


@pytest.mark.skipif(not WINDOWS, reason="junctions are Windows'")
def test_the_library_look_does_not_enter_a_junction(home, tmp_path):
    outside = make_repo(tmp_path / "outside" / "repo")
    write(home / "runs" / "1-20261119-100000" / "audio.mp3")
    make_junction(home / "runs" / "link", outside)
    report = run_cleanup(home, None)
    assert home / "runs" in report.removed and (outside / ".git" / "HEAD").exists()


def test_an_engine_setting_inside_the_transcripts_folder_never_reaches_its_notes(home, tmp_path):
    repo = make_repo(tmp_path / "work" / "transcripts")
    inside = repo / "youtube"
    write(inside / MANIFEST, "{}")  # an engine's manifest and marker are there, so only the guard stands between the
    mark(inside)  # notes and the delete
    report = run_cleanup(home, settings_for(home, engine=inside, transcripts=repo))
    assert (inside / "2026-11-19-a-talk-abc.md").exists() and inside in report.kept


def test_while_the_window_or_a_command_holds_the_lock_nothing_is_touched(home, canary):
    credential.save(canary)
    made = tool_files(home)
    held = lock.acquire(home)
    try:
        report = run_cleanup(home, settings_for(home))
    finally:
        held.release()
    assert report.running is True and report.removed == report.kept == report.failed == ()
    assert all(path.exists() for path in made) and key_is_stored()


def test_a_running_tool_asks_to_retry_and_cancel_leaves_everything_with_the_way_to_finish(home, tmp_path, boxes,
                                                                                          retries, canary):
    credential.save(canary)
    write(home / "line.db")
    held = lock.acquire(home)
    try:
        assert uninstall.main([]) == 1
    finally:
        held.release()
    assert (home / "line.db").exists() and key_is_stored()
    assert len(retries.texts) == 1 and boxes == []  # one Retry/Cancel box, no second box after Cancel
    asked = retries.texts[0]
    assert "Retry" in asked and str(home) in asked
    assert "if one was saved" in asked  # never says a key is stored: a person who never set the phone up has none
    assert "install Transcriber again and uninstall it" in asked  # the program files go next: say how to finish later
    note = report_file(tmp_path).read_text(encoding="utf-8")
    assert "stopped before changing anything" in note and "install Transcriber again and uninstall it" in note


def test_retry_after_the_tool_stops_runs_the_cleanup(home, tmp_path, boxes, retries, canary, monkeypatch):
    credential.save(canary)
    write(home / "line.db")
    held = [lock.acquire(home)]
    retries.answers.append(True)

    def let_go():
        if held:
            held.pop().release()

    def fake(text):  # the person closes Transcriber, then chooses Retry
        retries.texts.append(text)
        let_go()
        return retries.answers.pop(0)

    monkeypatch.setattr(uninstall, "_retry_box", fake)
    try:
        assert uninstall.main([]) == 0
    finally:
        let_go()  # never left held, even when the box was not asked
    assert len(retries.texts) == 1
    assert not (home / "line.db").exists() and not key_is_stored()
    assert "stopped before changing anything" not in report_file(tmp_path).read_text(encoding="utf-8")


def test_retry_while_the_tool_still_runs_asks_again(home, boxes, retries):
    write(home / "line.db")
    held = lock.acquire(home)
    retries.answers.extend([True, True])  # Retry twice, then Cancel
    try:
        assert uninstall.main([]) == 1
    finally:
        held.release()
    assert len(retries.texts) == 3 and (home / "line.db").exists()


def test_the_real_retry_box_is_retry_cancel_and_only_retry_counts(retries, monkeypatch):
    calls: list[tuple] = []
    answer = [4]  # IDRETRY

    class FakeUser32:
        def MessageBoxW(self, *args):
            calls.append(args)
            return answer[0]

    monkeypatch.setattr(uninstall, "_user32", lambda: FakeUser32())
    assert retries.real("Still running") is True
    window, text, title, flags = calls[0]
    assert window is None and text == "Still running" and title == uninstall.BOX_TITLE
    assert flags & 0xF == 0x5  # MB_RETRYCANCEL
    answer[0] = 2  # IDCANCEL
    assert retries.real("Still running") is False
    answer[0] = 0  # the box could not be shown
    assert retries.real("Still running") is False


def test_a_retry_box_that_cannot_be_shown_counts_as_cancel(retries, monkeypatch):
    def broken():
        raise OSError("no user32")

    monkeypatch.setattr(uninstall, "_user32", broken)
    assert retries.real("Still running") is False


def test_a_lock_that_cannot_be_looked_at_stops_the_cleanup(home, canary, monkeypatch):
    credential.save(canary)
    made = tool_files(home)

    def refused(folder):
        raise PermissionError("in use")

    monkeypatch.setattr(uninstall, "acquire", refused)
    report = run_cleanup(home, settings_for(home))
    assert report.running is True and report.removed == ()
    assert all(path.exists() for path in made) and key_is_stored()


def test_a_working_folder_that_cannot_be_looked_at_stops_the_cleanup_before_the_key(home, canary, monkeypatch):
    credential.save(canary)
    write(home / "line.db")
    real_lstat = uninstall.os.lstat

    def denied(path, *args, **kwargs):
        if Path(path) == home:
            raise PermissionError("denied")
        return real_lstat(path, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(uninstall.os, "lstat", denied)
        report = run_cleanup(home, settings_for(home))
    assert report.running is True and report.removed == ()
    assert key_is_stored() and (home / "line.db").exists()


def test_a_working_folder_that_is_not_there_still_lets_the_key_go(tmp_path, canary):
    credential.save(canary)
    report = run_cleanup(tmp_path / "never-made")
    assert report.running is False and report.key_removed is True and not key_is_stored()


def test_a_library_marker_spelled_in_other_capitals_is_still_seen(home):
    repo = home / "runs" / "notes"
    write(repo / ".git" / "HEAD", "ref: refs/heads/main\n")
    write(repo / ".STUDY-Transcriber-Repo", "marker\n")
    report = run_cleanup(home, None)
    assert (repo / ".git" / "HEAD").exists() and home / "runs" in report.kept


def test_the_lock_the_cleanup_takes_is_let_go_and_its_file_goes(home):
    write(home / "line.db")
    report = run_cleanup(home)
    assert not (home / "tool.lock").exists() and not home.exists()
    assert home / "tool.lock" not in report.removed  # made by taking the lock here, so not reported
    assert home / "line.db" in report.removed


def test_a_caption_in_use_keeps_the_marker_so_a_second_try_finishes(home, monkeypatch):
    captions = home / CAPTIONS_DIR
    mark(captions)
    srt = write(captions / "7.srt")
    real_remove = uninstall._remove_file

    def in_use(path):
        if path == srt:
            raise PermissionError("in use")
        real_remove(path)

    monkeypatch.setattr(uninstall, "_remove_file", in_use)
    first = run_cleanup(home)
    assert srt in first.failed and (captions / OWNED_MARKER).exists()
    monkeypatch.setattr(uninstall, "_remove_file", real_remove)
    second = run_cleanup(home)
    assert srt in second.removed and not captions.exists()


def test_an_engine_elsewhere_that_will_not_go_keeps_the_settings_naming_it(home, tmp_path, monkeypatch):
    elsewhere = make_engine(tmp_path / "engines" / "mine")
    write(home / "settings.env")
    real_tree = uninstall._delete_tree

    def stuck(work, path):
        if path == elsewhere:
            work.fail(path)
        else:
            real_tree(work, path)

    monkeypatch.setattr(uninstall, "_delete_tree", stuck)
    report = run_cleanup(home, settings_for(home, engine=elsewhere))
    assert elsewhere in report.failed and (home / "settings.env").exists() and home / "settings.env" in report.kept
    monkeypatch.setattr(uninstall, "_delete_tree", real_tree)
    report = run_cleanup(home, settings_for(home, engine=elsewhere))
    assert elsewhere in report.removed and not (home / "settings.env").exists()


def test_a_key_the_store_keeps_after_a_delete_is_deleted_again_until_gone(home, monkeypatch):
    stored = {"left": 3}

    def delete() -> bool:
        stored["left"] -= 1
        return True

    with monkeypatch.context() as patched:
        patched.setattr(credential, "delete", delete)
        patched.setattr(credential, "exists", lambda: stored["left"] > 0)
        patched.setattr(uninstall, "KEY_PAUSE", 0)
        report = run_cleanup(home)
    assert report.key_removed is True and stored["left"] == 0 and report.failed == ()


def test_a_key_still_there_after_every_try_is_reported_as_failed(home, monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(credential, "delete", lambda: True)
        patched.setattr(credential, "exists", lambda: True)
        patched.setattr(uninstall, "KEY_PAUSE", 0)
        report = run_cleanup(home)
    assert report.key_removed is False and len(report.failed) == 1
    assert credential.target().split("/")[-1] in str(report.failed[0])


def test_nothing_raises_out_of_cleanup(home, monkeypatch):
    write(home / "settings.env")

    def broken(*args, **kwargs):
        raise OSError("disk fault")

    monkeypatch.setattr(uninstall.os, "scandir", broken)
    monkeypatch.setattr(uninstall.shutil, "rmtree", broken)
    report = run_cleanup(home)
    assert isinstance(report, uninstall.CleanupReport)


# ---- main --------------------------------------------------------------------------------------------------------------

def report_file(tmp_path: Path) -> Path:
    return tmp_path / "temp" / "transcriber-uninstall.txt"


def test_main_cleans_the_working_folder_and_writes_the_report_without_a_box_when_nothing_was_left(home, tmp_path, boxes, canary):
    credential.save(canary)
    made = tool_files(home)
    assert uninstall.main([]) == 0
    assert [path for path in made if path.exists()] == [] and not home.exists() and not key_is_stored()
    text = report_file(tmp_path).read_text(encoding="utf-8")
    assert "Removed" in text and str(home / "settings.env") in text and canary not in text
    assert boxes == []


def test_main_shows_one_box_naming_what_was_kept(home, tmp_path, boxes):
    tool_files(home)
    repo = make_repo(home / "transcripts")
    assert uninstall.main([]) == 0  # the cleanup ran; kept items are not a failure
    assert len(boxes) == 1 and "Kept:" in boxes[0] and str(repo) in boxes[0]
    text = report_file(tmp_path).read_text(encoding="utf-8")
    assert "Kept" in text and str(repo) in text
    assert (repo / ".git" / "HEAD").exists()


def test_main_shows_a_box_when_something_failed(home, tmp_path, boxes):
    tool_files(home)
    with open(home / "line.db", "rb"):
        assert uninstall.main([]) == 0
    assert len(boxes) == 1 and str(home / "line.db") in boxes[0]
    assert str(home / "line.db") in report_file(tmp_path).read_text(encoding="utf-8")


def test_main_reads_the_settings_for_an_engine_elsewhere(home, tmp_path, boxes):
    engine = make_engine(tmp_path / "disk2" / "speech-engine")
    write(home / "settings.env", f"ENGINE_PATH={engine}\n")
    assert uninstall.main([]) == 0
    assert not engine.exists() and not home.exists() and boxes == []


def test_main_with_settings_that_cannot_be_read_still_cleans_the_default_places_and_keeps_the_rest(home, tmp_path, boxes):
    engine = make_engine(tmp_path / "disk2" / "speech-engine")
    write(home / "settings.env", f"NOT_A_SETTING=1\nENGINE_PATH={engine}\n")  # an unknown name: the file is unusable
    make_engine(home / "engine")
    repo = make_repo(home / "transcripts")
    assert uninstall.main([]) == 0
    assert not (home / "settings.env").exists() and not (home / "engine").exists()
    assert (engine / MANIFEST).exists()  # only the default engine location is considered
    assert (repo / ".git" / "HEAD").exists() and len(boxes) == 1


def test_main_uses_the_working_folder_the_environment_names(tmp_path, boxes, monkeypatch):
    other = tmp_path / "another-home"
    write(other / "settings.env")
    monkeypatch.setenv("STUDY_TRANSCRIBER_HOME", str(other))
    assert uninstall.main([]) == 0
    assert not other.exists()


def test_main_without_the_override_asks_for_the_local_app_data_folder(tmp_path, boxes, monkeypatch):
    monkeypatch.delenv("STUDY_TRANSCRIBER_HOME")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    write(tmp_path / "appdata" / "study-transcriber" / "settings.env")
    assert uninstall.main([]) == 0
    assert not (tmp_path / "appdata" / "study-transcriber").exists() and (tmp_path / "appdata").exists()


def test_main_returns_1_when_the_cleanup_could_not_run(home, tmp_path, boxes, monkeypatch):
    write(home / "settings.env")

    def broken(*args, **kwargs):
        raise RuntimeError("something unexpected")

    monkeypatch.setattr(uninstall, "cleanup", broken)
    assert uninstall.main([]) == 1
    assert (home / "settings.env").exists()
    assert len(boxes) == 1 and "could not" in boxes[0].lower()
    assert "could not" in report_file(tmp_path).read_text(encoding="utf-8").lower()


def test_main_takes_no_arguments(home, boxes):
    write(home / "settings.env")
    assert uninstall.main(["--something"]) == 1
    assert (home / "settings.env").exists() and boxes == []


def test_main_still_cleans_when_the_report_file_cannot_be_written(home, tmp_path, boxes, monkeypatch):
    write(home / "settings.env")
    write(home / "notes.txt")
    monkeypatch.setenv("TEMP", str(tmp_path / "no-such-folder" / "deeper"))
    monkeypatch.setenv("TMP", str(tmp_path / "no-such-folder" / "deeper"))
    assert uninstall.main([]) == 0
    assert not (home / "settings.env").exists() and len(boxes) == 1


def test_a_long_list_is_shortened_in_the_box_and_complete_in_the_file(home, tmp_path, boxes):
    names = [write(home / f"person-file-{number:03d}.txt") for number in range(60)]
    assert uninstall.main([]) == 0
    assert len(boxes) == 1 and len(boxes[0]) < 2500 and "more" in boxes[0] and str(report_file(tmp_path)) in boxes[0]
    text = report_file(tmp_path).read_text(encoding="utf-8")
    assert all(str(path) in text for path in names)


@pytest.mark.skipif(not WINDOWS, reason="the message box is Windows' own")
def test_the_real_message_box_is_a_plain_ok_box_from_user32(monkeypatch):
    calls: list[tuple] = []

    class FakeUser32:
        def MessageBoxW(self, *args):
            calls.append(args)
            return 1

    monkeypatch.setattr(uninstall, "_user32", lambda: FakeUser32())
    uninstall._message_box("Kept: something")
    assert len(calls) == 1
    window, text, title, flags = calls[0]
    assert window is None and text == "Kept: something" and title == uninstall.BOX_TITLE
    assert flags & 0xF == 0  # MB_OK, the one button
    assert hasattr(ctypes.WinDLL("user32"), "MessageBoxW")  # and the real library has the call (looked up, never called)


# ---- the command --------------------------------------------------------------------------------------------------------

def test_the_command_routes_cleanup_to_the_uninstall(monkeypatch):
    calls: list[list[str]] = []

    def fake(argv):
        calls.append(argv)
        return 7

    monkeypatch.setattr(uninstall, "main", fake)
    assert cli.main(["--cleanup"]) == 7
    assert calls == [[]]


def test_the_command_reads_cleanup_from_the_process_arguments_when_none_are_given(monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr(uninstall, "main", lambda argv: calls.append(argv) or 0)
    monkeypatch.setattr(sys, "argv", ["transcriber", "--cleanup"])
    assert cli.main() == 0 and calls == [[]]


@pytest.mark.parametrize("argv", [["--cleanup", "extra"], ["--cleanup", "--cleanup"], ["--cleanup", "add"],
                                  ["--cleanup", "--help"], ["extra", "--cleanup"], ["--cleanup=1"]])
def test_cleanup_with_other_arguments_is_refused(argv, monkeypatch, capsys):
    called: list[list[str]] = []
    monkeypatch.setattr(uninstall, "main", lambda args: called.append(args) or 0)
    assert cli.main(argv) == cli.EXIT_BAD_INPUT
    assert called == []
    assert capsys.readouterr().out == ""


def test_a_refused_cleanup_says_why(monkeypatch, capsys):
    monkeypatch.setattr(uninstall, "main", lambda args: pytest.fail("the clean-up must not run"))
    assert cli.main(["--cleanup", "extra"]) == cli.EXIT_BAD_INPUT
    assert "--cleanup" in capsys.readouterr().err


def test_other_commands_are_not_changed_by_the_route(monkeypatch):
    monkeypatch.setattr(uninstall, "main", lambda args: pytest.fail("the clean-up must not run"))
    assert cli.main(["--help"]) == 0
