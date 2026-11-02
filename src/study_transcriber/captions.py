"""Buzz and its captions: the command, the transcribe step, and reading the ``.srt`` it writes.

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

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from study_transcriber.download import StepFailed
from study_transcriber.proc import run
from study_transcriber.settings import Settings
from study_transcriber.startup import Tools

NO_SPEECH_MESSAGE = "No speech was found in that audio."
DAMAGED_MESSAGE = "The captions Buzz wrote are damaged, so part of the text would be missing."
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


def buzz_command(tools: Tools, audio: Path, out_dir: Path, model_size: str, word_list: str) -> list[str]:
    return [*tools.buzz, "add", "--task", "transcribe", "--model-type", "fasterwhisper", "--model-size",
            model_size, "--srt", "--prompt", word_list, "-d", str(out_dir), "--hide-gui", str(audio)]


def buzz_env(base: Mapping[str, str]) -> dict[str, str]:
    """A copy of ``base`` with Buzz's telemetry off, for Buzz's process only."""
    return {**base, "BUZZ_DISABLE_TELEMETRY": "true"}


def transcribe(tools: Tools, settings: Settings, audio: Path, out_dir: Path) -> list[Cue]:
    """Run Buzz on ``audio`` and read the captions it writes into ``out_dir``, which must be a new or
    empty folder so that the one ``.srt`` in it is this run's. Buzz has no time limit here. Every failure
    is a ``StepFailed("transcribe", ...)`` that says where the audio is kept; no speech is ``NoSpeech``."""
    kept = f"The audio is kept at: {audio}"
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        occupied = any(out_dir.iterdir())
    except OSError:
        raise StepFailed("transcribe", f"The folder for Buzz's captions could not be used. {kept}") from None
    if occupied:
        raise StepFailed("transcribe", f"The folder for Buzz's captions is not empty. {kept}")
    try:
        result = run(buzz_command(tools, audio, out_dir, settings.model_size, settings.word_list),
                     env=buzz_env(os.environ))
    except OSError:
        raise StepFailed("transcribe", f"Buzz could not be started. {kept}") from None
    if result.code != 0:
        raise StepFailed("transcribe", f"Buzz did not finish (exit code {result.code}). {kept}")
    try:
        files = [path for path in out_dir.iterdir() if path.suffix.lower() == ".srt" and path.is_file()]
        if len(files) != 1:
            raise StepFailed("transcribe", f"Buzz wrote {len(files)} caption files, not 1. {kept}")
        text = files[0].read_text(encoding="utf-8")  # strict: a bad byte is a failure, not a changed word
    except (OSError, UnicodeDecodeError):
        raise StepFailed("transcribe", f"Buzz wrote captions that could not be read. {kept}") from None
    try:
        return parse_srt(text)
    except NoSpeech as error:
        raise NoSpeech(f"{error.message} {kept}") from None
    except DamagedCaptions as error:
        raise DamagedCaptions(f"{error.message} {kept}") from None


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
