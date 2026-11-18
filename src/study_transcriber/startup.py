"""The programs the tool needs: where they are, and what to tell the person when one is missing."""

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from study_transcriber import resources
from study_transcriber.engine_setup import engine_problem
from study_transcriber.settings import Settings

Which = Callable[[str], str | None]


@dataclass(frozen=True)
class Tools:
    """Command prefixes, so a test can pass ``[sys.executable, fake_script]`` for a program."""

    ytdlp: list[str]
    engine: list[str]  # the helper's command prefix: [<engine>\python\python.exe, "-I", <helper path>]
    engine_dir: Path  # the engine folder: the helper's working folder, and where libs\ is for PATH
    ffprobe: list[str]
    hub_python: list[str]


@dataclass(frozen=True)
class StartupReport:
    blocking: list[str]  # problems that stop links being accepted
    warnings: list[str]  # problems to mention once


def tools_from(settings: Settings, which: Which = shutil.which) -> Tools:
    return Tools(
        ytdlp=[str(settings.ytdlp)],
        engine=[str(settings.engine / "python" / "python.exe"), "-I", str(resources.path("engine_helper.py"))],
        engine_dir=settings.engine,
        ffprobe=[which("ffprobe") or "ffprobe"],
        hub_python=[str(settings.hub_python)],
    )


def check_tools(settings: Settings, which: Which = shutil.which) -> StartupReport:
    """FFmpeg, FFprobe, yt-dlp and the speech engine must be found (the engine as its setup left it, by
    ``engine_problem``); Deno only matters for YouTube."""
    blocking: list[str] = []
    if not which("ffmpeg"):
        blocking.append("FFmpeg is not installed.")
    if not which("ffprobe"):
        blocking.append("FFprobe is not installed.")
    if not _found(settings.ytdlp, which):
        blocking.append(f"yt-dlp was not found at {settings.ytdlp}.")
    problem = engine_problem(settings.engine)
    if problem is not None:
        blocking.append(problem)
    warnings = [] if which("deno") else ["YouTube links may fail: Deno is not installed"]
    return StartupReport(blocking, warnings)


def _found(program: Path, which: Which) -> bool:
    """A file at that path, or a name the path search finds."""
    return program.is_file() or which(str(program)) is not None
