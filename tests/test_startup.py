"""The start checks: which programs are found, and what the tool then tells the person."""

from pathlib import Path

import pytest

from study_transcriber.settings import Settings
from study_transcriber.startup import check_tools, tools_from

FOUND = {
    "ffmpeg": r"C:\ff\ffmpeg.exe",
    "ffprobe": r"C:\ff\ffprobe.exe",
    "deno": r"C:\deno\deno.exe",
}


def make_settings(tmp_path: Path) -> Settings:
    ytdlp, buzz = tmp_path / "yt-dlp.exe", tmp_path / "Buzz.exe"
    ytdlp.write_bytes(b"")
    buzz.write_bytes(b"")
    return Settings(hub=tmp_path / "hub", hub_python=tmp_path / "hub" / "python.exe",
                    transcripts=tmp_path / "transcripts", transcripts_remote="", buzz=buzz, ytdlp=ytdlp, model_size="small", word_list="Python.", home=tmp_path)


def which_without(*missing: str):
    return lambda name: None if name in missing else FOUND.get(name)


def test_everything_present_gives_an_empty_report(tmp_path):
    report = check_tools(make_settings(tmp_path), which_without())
    assert report.blocking == [] and report.warnings == []


@pytest.mark.parametrize("name", ["FFmpeg", "FFprobe", "yt-dlp", "Buzz"])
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
        settings.buzz.unlink()
    report = check_tools(settings, which)
    assert len(report.blocking) == 1 and report.warnings == []
    assert report.blocking[0].startswith(name)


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
    assert tools.ytdlp == [str(settings.ytdlp)] and tools.buzz == [str(settings.buzz)]
    assert tools.hub_python == [str(settings.hub_python)]
    assert tools.ffprobe == [FOUND["ffprobe"]]


def test_tools_from_keeps_a_usable_ffprobe_name_when_it_is_not_found(tmp_path):
    assert tools_from(make_settings(tmp_path), which_without("ffprobe")).ffprobe == ["ffprobe"]
