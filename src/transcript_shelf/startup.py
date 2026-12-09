"""The programs the tool needs: where they are, and what to tell the person when one is missing."""

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from transcript_shelf import resources, search_path
from transcript_shelf.engine_setup import engine_problem
from transcript_shelf.settings import Settings

Which = Callable[[str], str | None]


@dataclass(frozen=True)
class Tools:
    """Command prefixes, so a test can pass ``[sys.executable, fake_script]`` for a program."""

    ytdlp: list[str]
    engine: list[str]  # the helper's command prefix: [<engine>\python\python.exe, "-I", <helper path>]
    engine_dir: Path  # the engine folder: the helper's working folder, and where libs\ is for PATH
    ffprobe: list[str]
    home: Path | None = None  # the app's own folder: yt-dlp starts there, never in the folder the person's shell is in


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
        home=settings.home,
    )


def check_tools(settings: Settings, which: Which = shutil.which,
                refresh: Callable[[], list[str]] = search_path.refresh) -> StartupReport:
    """FFmpeg, FFprobe, yt-dlp and the speech engine must be found (the engine as its setup left it and for the device
    the settings name, by ``engine_problem``); Deno only matters for YouTube. The saved search path is read first (once, on
    the main thread, where every start check runs), so a program installed after the tool opened is found, and is found by
    every program the tool starts afterwards."""
    refresh()
    blocking: list[str] = []
    if not which("ffmpeg"):
        blocking.append("FFmpeg is not installed.")
    if not which("ffprobe"):
        blocking.append("FFprobe is not installed.")
    if not _found(settings.ytdlp, which):
        blocking.append(f"yt-dlp was not found at {settings.ytdlp}.")
    problem = engine_problem(settings.engine, settings.engine_device)
    if problem is not None:
        blocking.append(problem)
    warnings = [] if which("deno") else ["YouTube links may fail: Deno is not installed"]
    return StartupReport(blocking, warnings)


@dataclass(frozen=True)
class Program:
    """One line of the Settings screen's list of programs: where it was found, or None when it was not."""

    name: str
    where: str | None
    optional: bool = False
    note: str = ""  # why it is only optional, in plain words, when there is a reason to say


GIT_ONLY_FOR_A_LIBRARY = "needed for a study library"


def programs_found(settings: Settings, which: Which = shutil.which) -> list[Program]:
    """Where each program the tool uses is, read the way the start checks read them (nothing is changed or created):
    FFmpeg, FFprobe, yt-dlp, Git, Deno (only YouTube needs it) and the speech engine. Git is a library's need only: with
    the transcripts kept in a plain folder it is listed as optional, with the reason."""
    ytdlp = str(settings.ytdlp) if settings.ytdlp.is_file() else which(str(settings.ytdlp))
    engine = str(settings.engine) if engine_problem(settings.engine, settings.engine_device) is None else None
    folder = settings.keep_as == "folder"
    git = Program("Git", which("git"), optional=folder, note=GIT_ONLY_FOR_A_LIBRARY if folder else "")
    return [Program("FFmpeg", which("ffmpeg")), Program("FFprobe", which("ffprobe")), Program("yt-dlp", ytdlp), git,
            Program("Deno", which("deno"), optional=True), Program("Speech engine", engine)]


def _found(program: Path, which: Which) -> bool:
    """A file at that path, or a name the path search finds."""
    return program.is_file() or which(str(program)) is not None
