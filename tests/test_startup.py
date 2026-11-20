"""The start checks: which programs are found, and what the tool then tells the person."""

import json
import sys
from pathlib import Path

import pytest

from study_transcriber import engine_setup, resources
from study_transcriber.settings import Settings
from study_transcriber.startup import check_tools, programs_found, tools_from

FOUND = {
    "ffmpeg": r"C:\ff\ffmpeg.exe",
    "ffprobe": r"C:\ff\ffprobe.exe",
    "deno": r"C:\deno\deno.exe",
}
ENGINE_FILES = {"python/python.exe": b"exe", "libs/cublas64_12.dll": b"dll", "model/model.bin": b"model"}


def make_engine(folder: Path) -> None:
    """A whole engine folder as the setup leaves it (small fake files and their manifest)."""
    for rel, data in ENGINE_FILES.items():
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
        (folder / rel).write_bytes(data)
    manifest = {"setup_version": engine_setup.SETUP_VERSION,
                "files": [{"path": rel, "size": len(data)} for rel, data in ENGINE_FILES.items()]}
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
    assert report.blocking == [engine_setup.engine_problem(settings.engine)]  # Task 3's message, as it is


@pytest.mark.parametrize("damage, message", [
    (lambda e: (e / "libs" / "cublas64_12.dll").unlink(), "The speech engine is incomplete. Run the engine setup again."),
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


# ---- the Settings screen's list of programs found (Task 13) --------------------------------------------------------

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
