"""The start checks: which programs are found, and what the tool then tells the person."""

import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from transcript_shelf import engine_setup, resources
from transcript_shelf.settings import Settings
from transcript_shelf.startup import check_tools, programs_found, tools_from

FOUND = {
    "ffmpeg": r"C:\ff\ffmpeg.exe",
    "ffprobe": r"C:\ff\ffprobe.exe",
    "deno": r"C:\deno\deno.exe",
}
ENGINE_FILES = {"python/python.exe": b"exe", "libs/cublas64_12.dll": b"dll", "libs/cublasLt64_12.dll": b"dll2",
                "model/model.bin": b"model"}


def make_engine(folder: Path, device: str = "gpu", legacy: bool = False) -> None:
    """A whole engine folder as the setup leaves it (small fake files and their manifest): the graphics card's, the
    processor's (no cuBLAS), or the legacy one of the first install (version 1, no device field)."""
    files = {rel: data for rel, data in ENGINE_FILES.items() if device == "gpu" or not rel.startswith("libs/")}
    for rel, data in files.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_bytes(data)
    listed = [{"path": rel, "size": len(data)} for rel, data in files.items()]
    manifest = ({"setup_version": 1, "files": listed} if legacy
                else {"setup_version": engine_setup.SETUP_VERSION, "device": device, "files": listed})
    (folder / engine_setup.MANIFEST).write_text(json.dumps(manifest), encoding="utf-8")


def make_settings(tmp_path: Path) -> Settings:
    ytdlp, engine = tmp_path / "yt-dlp.exe", tmp_path / "engine"
    ytdlp.write_bytes(b"")
    make_engine(engine)
    return Settings(transcripts=tmp_path / "transcripts", transcripts_remote="", engine=engine, ytdlp=ytdlp,
                    word_list="Python.", home=tmp_path)


def which_without(*missing: str):
    return lambda name: None if name in missing else FOUND.get(name)


def test_everything_present_gives_an_empty_report(tmp_path):
    report = check_tools(make_settings(tmp_path), which_without())
    assert report.blocking == [] and report.warnings == []


@pytest.mark.parametrize("name", ["FFmpeg", "FFprobe", "yt-dlp", "engine"])
def test_each_missing_tool_blocks(tmp_path, name):
    settings = make_settings(tmp_path)
    which = which_without()
    if name == "FFmpeg":
        which = which_without("ffmpeg")
    elif name == "FFprobe":
        which = which_without("ffprobe")
    elif name == "yt-dlp":
        settings.ytdlp.unlink()
    else:
        (settings.engine / engine_setup.MANIFEST).unlink()
    report = check_tools(settings, which)
    assert len(report.blocking) == 1 and report.warnings == []
    assert report.blocking[0].startswith(name if name != "engine" else "The speech engine is not set up")


def test_startup_blocks_without_engine_python(tmp_path):
    settings = make_settings(tmp_path)
    (settings.engine / "python" / "python.exe").unlink()
    report = check_tools(settings, which_without())
    assert report.blocking == ["The speech engine is incomplete. Run the engine setup again."] and report.warnings == []
    assert report.blocking == [engine_setup.engine_problem(settings.engine, "gpu")]  # the engine check's own message, as it is


@pytest.mark.parametrize("damage, message", [
    (lambda e: (e / "libs" / "cublas64_12.dll").unlink(), "The speech engine is incomplete. Run the engine setup again."),
    (lambda e: (e / "libs" / "cublasLt64_12.dll").unlink(), "The speech engine is incomplete. Run the engine setup again."),
    (lambda e: (e / "model" / "model.bin").write_bytes(b"longer than it was"),
     "The speech engine is incomplete. Run the engine setup again."),
    (lambda e: (e / engine_setup.MANIFEST).unlink(), "The speech engine is not set up. Run the engine setup."),
    (lambda e: (e / engine_setup.MANIFEST).write_text(json.dumps({"setup_version": 0, "files": []}), encoding="utf-8"),
     "The speech engine is from a different setup. Run the engine setup again."),
])
def test_each_engine_problem_blocks_with_the_setups_own_words(tmp_path, damage, message):
    settings = make_settings(tmp_path)
    damage(settings.engine)
    assert check_tools(settings, which_without()).blocking == [message]


def test_a_missing_engine_folder_blocks_and_does_not_create_it(tmp_path):
    settings = make_settings(tmp_path)
    settings = Settings(**{**settings.__dict__, "engine": tmp_path / "nowhere"})
    assert check_tools(settings, which_without()).blocking == ["The speech engine is not set up. Run the engine setup."]
    assert not (tmp_path / "nowhere").exists()


def test_the_engine_problem_comes_with_the_other_blocking_problems_not_instead_of_them(tmp_path):
    settings = make_settings(tmp_path)
    settings.ytdlp.unlink()
    (settings.engine / engine_setup.MANIFEST).unlink()
    blocking = check_tools(settings, which_without("ffmpeg")).blocking
    assert len(blocking) == 3 and blocking[0].startswith("FFmpeg") and blocking[-1].startswith("The speech engine")


def test_the_check_does_not_look_for_buzz(tmp_path):
    settings = make_settings(tmp_path)
    assert not hasattr(settings, "buzz")
    assert not any("Buzz" in text for text in check_tools(settings, which_without("ffmpeg")).blocking)


def test_missing_deno_warns_only(tmp_path):
    report = check_tools(make_settings(tmp_path), which_without("deno"))
    assert report.blocking == []
    assert report.warnings == ["YouTube links may fail: Deno is not installed"]


def test_a_program_set_as_a_bare_name_is_found_on_the_path(tmp_path):
    settings = make_settings(tmp_path)
    settings = Settings(**{**settings.__dict__, "ytdlp": Path("yt-dlp")})
    assert check_tools(settings, lambda name: FOUND.get(name) or r"C:\bin\yt-dlp.exe").blocking == []
    assert len(check_tools(settings, which_without()).blocking) == 1


def test_tools_from_gives_command_prefixes(tmp_path):
    settings = make_settings(tmp_path)
    tools = tools_from(settings, which_without())
    assert tools.ytdlp == [str(settings.ytdlp)]
    assert not hasattr(tools, "hub_python")  # the tool checks notes itself
    assert tools.ffprobe == [FOUND["ffprobe"]]


def test_tools_from_runs_the_helper_with_the_engines_own_isolated_python(tmp_path):
    settings = make_settings(tmp_path)
    tools = tools_from(settings, which_without())
    assert tools.engine == [str(settings.engine / "python" / "python.exe"), "-I",
                            str(resources.path("engine_helper.py"))]
    assert tools.engine_dir == settings.engine
    assert Path(tools.engine[2]).is_file()
    assert sys.executable not in tools.engine  # never the tool's own Python


def test_tools_from_keeps_a_usable_ffprobe_name_when_it_is_not_found(tmp_path):
    assert tools_from(make_settings(tmp_path), which_without("ffprobe")).ffprobe == ["ffprobe"]


# ---- the Settings screen's list of programs found ------------------------------------------------------------------

def test_programs_found_lists_each_program_and_where_it_is(tmp_path):
    settings = make_settings(tmp_path)
    found = programs_found(settings, lambda name: FOUND.get(name) or (r"C:\git\git.exe" if name == "git" else None))
    assert [(p.name, p.optional) for p in found] == [
        ("FFmpeg", False), ("FFprobe", False), ("yt-dlp", False), ("Git", False), ("Deno", True),
        ("Speech engine", False)]
    where = {p.name: p.where for p in found}
    assert where == {"FFmpeg": FOUND["ffmpeg"], "FFprobe": FOUND["ffprobe"], "yt-dlp": str(settings.ytdlp),
                     "Git": r"C:\git\git.exe", "Deno": FOUND["deno"], "Speech engine": str(settings.engine)}


def test_programs_found_says_what_is_missing_without_touching_anything(tmp_path):
    settings = make_settings(tmp_path)
    settings.ytdlp.unlink()
    (settings.engine / engine_setup.MANIFEST).unlink()
    found = {p.name: p.where for p in programs_found(settings, which_without("ffmpeg", "deno", "git"))}
    assert found["FFmpeg"] is None and found["Deno"] is None and found["Git"] is None
    assert found["yt-dlp"] is None and found["Speech engine"] is None
    assert found["FFprobe"] == FOUND["ffprobe"]
    assert not settings.ytdlp.exists()


def test_programs_found_agrees_with_the_start_check(tmp_path):
    settings = make_settings(tmp_path)
    which = which_without("ffprobe")
    missing = {p.name for p in programs_found(settings, which) if p.where is None and not p.optional}
    assert missing == {"FFprobe", "Git"} and len(check_tools(settings, which).blocking) == 1  # Git is not a start check


# ---- Git is only a library's need --------------------------------------------------------------------------------------

def test_git_is_optional_in_folder_mode_and_says_why(tmp_path):
    from dataclasses import replace

    settings = replace(make_settings(tmp_path), keep_as="folder")
    found = {p.name: p for p in programs_found(settings, which_without("git"))}
    assert found["Git"].optional is True and found["Git"].where is None
    assert found["Git"].note == "needed for a study library"
    assert all(p.note == "" for name, p in found.items() if name != "Git")  # no other program has a reason attached
    present = {p.name: p for p in programs_found(settings, lambda name: r"C:\git\git.exe" if name == "git" else FOUND.get(name))}
    assert present["Git"].where == r"C:\git\git.exe" and present["Git"].optional is True


def test_git_stays_required_in_a_library_and_has_no_note(tmp_path):
    found = {p.name: p for p in programs_found(make_settings(tmp_path), which_without("git"))}
    assert found["Git"].optional is False and found["Git"].note == ""


# ---- the engine is checked for the device the settings name --------------------------------------------------------------

def test_a_legacy_engine_with_the_default_device_passes_the_start_check(tmp_path):
    """An older install's engine (a version 1 manifest, no device field) and no ENGINE_DEVICE line: nothing changes for it."""
    settings = make_settings(tmp_path)
    make_engine(settings.engine, legacy=True)
    assert settings.engine_device == "gpu"
    assert check_tools(settings, which_without()).blocking == []
    assert {p.name: p.where for p in programs_found(settings, which_without())}["Speech engine"] == str(settings.engine)


def test_a_processor_engine_passes_when_the_settings_say_processor(tmp_path):
    settings = replace(make_settings(tmp_path), engine_device="cpu")
    shutil.rmtree(settings.engine)  # the graphics card's engine make_settings made goes
    make_engine(settings.engine, "cpu")
    assert check_tools(settings, which_without()).blocking == []
    assert {p.name: p.where for p in programs_found(settings, which_without())}["Speech engine"] == str(settings.engine)


@pytest.mark.parametrize("have, setting, words", [
    ("gpu", "cpu", "set up for the graphics card, but the settings use the processor"),
    ("cpu", "gpu", "set up for the processor, but the settings use the graphics card"),
])
def test_an_engine_for_the_other_device_blocks_in_plain_words(tmp_path, have, setting, words):
    settings = replace(make_settings(tmp_path), engine_device=setting)
    shutil.rmtree(settings.engine)
    make_engine(settings.engine, have)
    [problem] = check_tools(settings, which_without()).blocking
    assert words in problem and problem == engine_setup.engine_problem(settings.engine, setting)
    assert {p.name: p.where for p in programs_found(settings, which_without())}["Speech engine"] is None  # not found for this device


def test_the_start_check_never_asks_for_git_in_either_mode(tmp_path):
    from dataclasses import replace

    asked = []

    def which(name):
        asked.append(name)
        return FOUND.get(name)

    settings = make_settings(tmp_path)
    for each in (settings, replace(settings, keep_as="folder")):
        assert check_tools(each, which).blocking == []
    assert "git" not in asked  # the repo check, not the tool check, is what a library needs git for


def test_the_start_checks_refresh_the_search_path_once_before_they_look(tmp_path):
    events = []

    def which(name):
        events.append(f"which {name}")
        return FOUND.get(name)

    check_tools(make_settings(tmp_path), which, refresh=lambda: events.append("refresh") or [])
    assert events.count("refresh") == 1 and events[0] == "refresh"  # first, so every look after it sees what it added
    assert any(event.startswith("which") for event in events)


def test_the_start_checks_and_the_setup_screen_use_the_real_search_path_refresh_by_default():
    import inspect

    from transcript_shelf import search_path, setup_screen

    assert inspect.signature(check_tools).parameters["refresh"].default is search_path.refresh
    assert inspect.signature(setup_screen.SetupScreen).parameters["refresh_path"].default is search_path.refresh
    # the Settings list of programs looks at the path as it is: it runs on the background thread, which never refreshes it
    assert "refresh" not in inspect.signature(programs_found).parameters


def test_a_program_added_to_the_saved_path_after_the_start_is_found_by_the_next_check(tmp_path):
    settings = make_settings(tmp_path)
    installed = []  # an install made while the tool was open: it shows up in the search path only at the refresh

    def which(name):
        return FOUND.get(name) if installed or name not in ("ffmpeg", "ffprobe", "deno") else None

    before = check_tools(settings, which, refresh=lambda: [])
    assert before.blocking == ["FFmpeg is not installed.", "FFprobe is not installed."] and before.warnings
    after = check_tools(settings, which, refresh=lambda: installed.append("added") or ["C:\\ff"])
    assert after.blocking == [] and after.warnings == []

