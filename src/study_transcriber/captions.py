"""The transcriber and its captions: the helper's command, the transcribe step, and reading the ``.srt`` it writes.

The captions are made from strangers' audio, so ``parse_srt`` accepts only the shapes a real caption
file has and gives back either cues, ``NoSpeech`` (no cue at all) or ``DamagedCaptions``, nothing
else. A file is a run of blocks separated by blank lines; a block is an optional cue number, a time
line ``HH:MM:SS,mmm --> HH:MM:SS,mmm`` and one or more text lines. Everything after the time line up
to the blank line is text, so a spoken line that looks like a number or a time stays words. Words
never vanish quietly: when the file has valid cues, a block that holds anything but a valid cue is
``DamagedCaptions``, except a block with a good time line and no text, which holds no words and is
skipped. Lines are cut only at ``\\n``, ``\\r\\n`` and ``\\r``, and each line is read once, so the
time taken grows in step with the size of the file.
"""

import json
import math
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from study_transcriber.download import StepFailed
from study_transcriber.proc import run_watched
from study_transcriber.settings import Settings
from study_transcriber.startup import Tools

ENGINE_STALL_SECONDS = 600  # no new caption for this long and the helper is stopped (design 2026-11-02)
CAPTIONS_NAME = "captions.srt"  # what the helper renames its finished ``.part`` file to
_STDERR_NAME = "engine.err"  # the helper's stderr, kept in the out dir for diagnosis; never shown
_MAX_PROGRESS_LINE = 200  # a progress line is about 40 characters; a longer line is not one
_GRAPHICS_EXIT_CODE = 30  # the helper's exit codes (engine_helper.EXIT_ENGINE, EXIT_AUDIO)
_AUDIO_EXIT_CODE = 31
NO_SPEECH_MESSAGE = "No speech was found in that audio."
DAMAGED_MESSAGE = "The captions the transcriber wrote are damaged, so part of the text would be missing."
STALL_MESSAGE = "No new text for {minutes}, so the run was stopped."
UNSTOPPABLE_MESSAGE = ("The stuck run could not be stopped. Close this window and open it again; "
                       "if links still fail, restart the laptop.")
_EMPTY = "empty"  # what ``_cue`` says about a block with a time line and no text
_DAMAGED = "damaged"
_MAX_NUMBER_DIGITS = 12
_MAX_TIME_LINE = 40  # a time line is 29 characters; a longer line is not one, so it is never matched
_TIME_LINE = re.compile(
    r"(\d\d):([0-5]\d):([0-5]\d),(\d{3}) --> (\d\d):([0-5]\d):([0-5]\d),(\d{3})", re.ASCII)


class NoSpeech(StepFailed):
    """The captions hold no usable cue: the file is empty, damaged, or the audio had no speech."""

    def __init__(self, message: str = NO_SPEECH_MESSAGE) -> None:
        super().__init__("transcribe", message)


class EngineUnusable(StepFailed):
    """The engine helper ended with its exit code 30: the engine could not be used (the graphics card, or any failure
    from loading the engine to the first caption). The window offers "Use the processor instead" on this kind of failure,
    known by the failure the worker records on its row (kind and ``device``, which is the device this attempt ran on), never by
    reading its message."""

    def __init__(self, message: str, device: str = "") -> None:
        super().__init__("transcribe", message)
        self.device = device


class DamagedCaptions(StepFailed):
    """The file has valid cues but also text that is not a valid cue, so a transcript made from it
    would quietly lack words."""

    def __init__(self, message: str = DAMAGED_MESSAGE) -> None:
        super().__init__("transcribe", message)


@dataclass(frozen=True)
class Cue:
    start: float  # seconds
    end: float
    text: str


def engine_command(tools: Tools, audio: Path, out_dir: Path, word_list: str) -> list[str]:
    """The helper's command: its prefix (the engine's own Python, ``-I``, the helper) and then the three
    positional arguments it reads (``engine_helper.parse_args``). Run it with ``engine_dir`` as the working folder."""
    return [*tools.engine, str(audio), str(out_dir), word_list]


def engine_env(base: Mapping[str, str], engine_dir: Path, device: str) -> dict[str, str]:
    """A copy of ``base`` for the helper's process only: the engine's ``libs`` first on ``PATH`` (so its CUDA
    libraries are the ones that load), the engine's network and telemetry switches off, and the device the run is for
    (``gpu`` or ``cpu``) in ``STUDY_TRANSCRIBER_DEVICE``, the tool's word and never one it inherited."""
    env = dict(base)
    path_name = next((name for name in env if name.upper() == "PATH"), "PATH")  # Windows spells it any way
    env[path_name] = os.pathsep.join(part for part in (str(engine_dir / "libs"), env.get(path_name, "")) if part)
    env["HF_HUB_OFFLINE"] = "1"
    env["ORT_DISABLE_TELEMETRY"] = "1"
    env["STUDY_TRANSCRIBER_DEVICE"] = device
    return env


def progress_value(line: str) -> tuple[float, float] | None:
    """``(at, of)`` from one line the helper printed, or None when the line is anything else. Only a JSON object
    with exactly the keys ``at`` and ``of``, each a number (not a bool), finite and not negative, counts; a line
    over 200 characters is never read."""
    if len(line) > _MAX_PROGRESS_LINE:
        return None
    try:
        data = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.keys() != {"at", "of"}:
        return None
    at, of = data["at"], data["of"]
    if type(at) not in (int, float) or type(of) not in (int, float):
        return None
    try:
        at, of = float(at), float(of)
    except OverflowError:
        return None
    if not (math.isfinite(at) and math.isfinite(of)) or at < 0 or of < 0:
        return None
    return at, of


def _ignore_progress(at: float, of: float) -> None:
    pass


def transcribe(tools: Tools, settings: Settings, audio: Path, out_dir: Path,
               on_progress: Callable[[float, float], None] = _ignore_progress,
               stall_seconds: float = ENGINE_STALL_SECONDS, **watch) -> list[Cue]:
    """Run the engine helper on ``audio`` and read the ``captions.srt`` it writes into ``out_dir``, which must be a
    new or empty folder so that the file in it is this run's. The helper prints one progress line per caption;
    ``on_progress(at, of)`` hears each line that moves forward (``at`` bigger than the last one heard), and a run
    with no such line for ``stall_seconds`` is stopped, children included (``watch`` passes ``clock``, ``tick`` and
    ``kill_wait`` on to the runner; tests use it). Every failure is a ``StepFailed("transcribe", ...)`` that says
    where the audio is kept; no speech is ``NoSpeech``. What the helper says on stderr stays in ``out_dir``."""
    kept = f"The audio is kept at: {audio}"
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        occupied = any(out_dir.iterdir())
    except OSError:
        raise StepFailed("transcribe", f"The folder for the transcriber's captions could not be used. {kept}") from None
    if occupied:
        raise StepFailed("transcribe", f"The folder for the transcriber's captions is not empty. {kept}")
    last_at: list[float] = []  # the last ``at`` accepted, once there is one

    def on_line(line: str) -> bool:
        value = progress_value(line)
        if value is None or (last_at and value[0] <= last_at[0]):
            return False
        last_at[:] = [value[0]]
        on_progress(*value)
        return True

    try:
        result = run_watched(engine_command(tools, audio, out_dir, settings.word_list),
                             engine_env(os.environ, tools.engine_dir, settings.engine_device), tools.engine_dir,
                             out_dir / _STDERR_NAME,
                             on_line, stall_seconds, **watch)
    except OSError:
        raise StepFailed("transcribe", f"The transcriber could not be started. {kept}") from None
    if result.unstoppable:
        raise StepFailed("transcribe", f"{UNSTOPPABLE_MESSAGE} {kept}")
    if result.stalled:
        minutes = int(stall_seconds // 60)
        raise StepFailed("transcribe", f"{STALL_MESSAGE.format(minutes=_minutes(minutes))} {kept}")
    if result.code == _GRAPHICS_EXIT_CODE:
        where = "the processor" if settings.engine_device == "cpu" else "the graphics card"
        raise EngineUnusable(f"The speech engine could not be used on {where}. {kept}", settings.engine_device)
    if result.code == _AUDIO_EXIT_CODE:
        raise StepFailed("transcribe", f"That audio could not be read. {kept}")
    if result.code != 0:
        raise StepFailed("transcribe", f"The transcriber did not finish (exit code {result.code}). {kept}")
    try:
        text = (out_dir / CAPTIONS_NAME).read_text(encoding="utf-8")  # strict: a bad byte is a failure, not a changed word
    except (OSError, UnicodeDecodeError):
        raise StepFailed("transcribe", f"The transcriber finished without readable captions. {kept}") from None
    try:
        return parse_srt(text)
    except NoSpeech as error:
        raise NoSpeech(f"{error.message} {kept}") from None
    except DamagedCaptions as error:
        raise DamagedCaptions(f"{error.message} {kept}") from None


def _minutes(count: int) -> str:
    return f"{count} minute" + ("" if count == 1 else "s")


def parse_srt(text: str) -> list[Cue]:
    """The cues in ``.srt`` text, in file order. Raises ``NoSpeech`` when there is no cue at all and
    ``DamagedCaptions`` when there are cues but some block with words in it is not one (and nothing else)."""
    lines = text.removeprefix("﻿").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues: list[Cue] = []
    damaged = False
    block: list[str] = []
    for line in [*lines, ""]:
        stripped = line.strip()
        if stripped:
            block.append(stripped)
            continue
        if block:
            cue = _cue(block)
            if isinstance(cue, Cue):
                cues.append(cue)
            elif cue == _DAMAGED:
                damaged = True
            block = []
    if not cues:
        raise NoSpeech()
    if damaged:
        raise DamagedCaptions()
    return cues


def _cue(block: list[str]) -> Cue | str:
    """The cue a block holds; ``_EMPTY`` for a good time line with no text after it (no words are
    lost by skipping it); ``_DAMAGED`` for any other shape (the cue number may be missing)."""
    time_at = 1 if _is_number(block[0]) else 0
    if time_at >= len(block):
        return _DAMAGED
    times = _times(block[time_at])
    if times is None:
        return _DAMAGED
    if len(block) == time_at + 1:
        return _EMPTY
    if times[1] < times[0]:
        return _DAMAGED
    return Cue(times[0] / 1000, times[1] / 1000, " ".join(block[time_at + 1:]))


def _is_number(line: str) -> bool:
    return len(line) <= _MAX_NUMBER_DIGITS and line.isascii() and line.isdigit()


def _times(line: str) -> tuple[int, int] | None:
    """Start and end in whole milliseconds from a time line; None when it is another shape."""
    if len(line) > _MAX_TIME_LINE:
        return None
    match = _TIME_LINE.fullmatch(line)
    if match is None:
        return None
    h1, m1, s1, ms1, h2, m2, s2, ms2 = (int(part) for part in match.groups())
    start = ((h1 * 60 + m1) * 60 + s1) * 1000 + ms1
    end = ((h2 * 60 + m2) * 60 + s2) * 1000 + ms2
    return start, end
