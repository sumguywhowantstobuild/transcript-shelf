"""The engine helper: speech to a caption file, run by the tool as ``<engine>\\python\\python.exe -I engine_helper.py``.

    engine_helper.py <audio> <out dir> <word list>     transcribe, report progress, write <out dir>\\captions.srt
                                                       and <out dir>\\subtitles.srt
    engine_helper.py --self-check                      load the engine and the model, encode one block, exit

Both need ``TRANSCRIPT_SHELF_DEVICE`` in the environment, ``gpu`` or ``cpu``: the tool sets it on every run (a missing or
other value is a wrong call and exits 2 before anything of the engine is imported). ``gpu`` loads the model on the graphics
card; ``cpu`` loads it on the processor with ``compute_type="int8"``.

It prints one JSON line per caption on stdout (``{"at": 9.5, "of": 886.9}``, seconds), the tool's only sign of
life, and writes ``captions.srt.part`` beside it, renaming it to ``captions.srt`` when every caption is in. What it
says on stderr is for diagnosis only and is never shown. Exit codes: 0 done; 2 wrong arguments (also an output folder
that already holds ``captions.srt``, ``subtitles.srt`` or either ``.part`` file); 30 the engine or the graphics card (any
failure from the engine's import to the first caption, and any self-check failure); 31 the audio could not be decoded;
1 anything else.

The engine's captions are about 30 seconds each, too long for a video player. The call asks for word times, and when
every caption is in, ``short_lines`` (below) builds subtitles of one or two short lines from them (design 2026-11-26,
section 2) and writes them to ``subtitles.srt`` before ``captions.srt`` is put in its place. That part is optional: any
failure in it removes its own partial file and the run carries on with exit 0 and the long captions alone.

It runs under the engine's own Python, where the tool's package is not installed, so it imports the standard library
only at the top and never imports ``transcript_shelf``; the engine (``numpy``, ``onnxruntime``, ``faster_whisper``) is
imported inside the functions that need it, so the tool's tests can import this module without the engine.
"""

import bisect
import json
import math
import os
import subprocess
import sys
import traceback
from dataclasses import dataclass
from pathlib import Path

EXIT_OTHER = 1
EXIT_USAGE = 2
EXIT_ENGINE = 30  # the engine or the graphics card
EXIT_AUDIO = 31  # the audio could not be decoded
USAGE = "usage: engine_helper.py --self-check | engine_helper.py <audio> <out dir> <word list>"
DEVICE_VARIABLE = "TRANSCRIPT_SHELF_DEVICE"
DEVICES = ("gpu", "cpu")
DEVICE_USAGE = f"usage: set {DEVICE_VARIABLE} to gpu or cpu"
SELF_CHECK_FLAG = "--self-check"
PART_NAME = "captions.srt.part"
CAPTIONS_NAME = "captions.srt"
SUBTITLES_NAME = "subtitles.srt"  # the short lines; the tool mirrors this name in worker.py (it never imports this file)
SUBTITLES_PART_NAME = "subtitles.srt.part"
OUTPUT_NAMES = (CAPTIONS_NAME, SUBTITLES_NAME, PART_NAME, SUBTITLES_PART_NAME)
OUTPUT_USAGE = "usage: the output folder already holds captions.srt, subtitles.srt or a .part file of an earlier run"
_SAMPLE_RATE = 16000  # what FFmpeg is asked for, and what the model reads
# The demuxers FFmpeg may use on the audio: self-contained media files only (mp4/m4a/mov, mkv/webm, mp3, wav, aac, ogg,
# flac, avi, wma/wmv). The tool's own FFprobe look at a dropped file uses the same list (``worker.FILE_FORMATS``).
FORMAT_WHITELIST = "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,aac,ogg,flac,avi,asf"
_BLOCK_SECONDS = 30  # the self-check encodes one block this long: the model's own window
_BLOCK_FRAMES = 3000  # the feature frames in one block
_MAX_MILLISECONDS = 359_999_999  # 99:59:59,999: the most an ``HH:MM:SS,mmm`` stamp the tool reads can hold


@dataclass(frozen=True)
class Args:
    self_check: bool
    audio: Path | None
    out_dir: Path | None
    word_list: str


class DecodeError(Exception):
    """FFmpeg could not turn the audio into samples."""


def parse_args(argv: list[str]) -> Args:
    """``--self-check`` alone, or the audio, the out folder and the word list, in that order. The word list is
    free text and may start with a dash; the audio and the out folder never do (the tool gives full paths), so an
    option-shaped one is a wrong argument list. Anything else exits 2 with one line of usage on stderr."""
    if list(argv) == [SELF_CHECK_FLAG]:
        return Args(True, None, None, "")
    if len(argv) == 3 and not argv[0].startswith("-") and not argv[1].startswith("-"):
        return Args(False, Path(argv[0]), Path(argv[1]), argv[2])
    print(USAGE, file=sys.stderr)
    raise SystemExit(EXIT_USAGE)


# -- the pure parts -----------------------------------------------------------------------------------------------


def progress_line(at: float, of: float) -> str:
    return json.dumps({"at": round(at, 3), "of": round(of, 3)})


def ffmpeg_command(audio: Path) -> list[str]:
    """Decode to raw 16 kHz mono 16-bit samples on stdout (FFmpeg found on ``PATH``): the design's flags, the ones
    the trial proved. faster-whisper's own decoder is not used (it fails on the ``av`` 19 a plain install picks).
    The input may only be read as a plain file (``-protocol_whitelist file``) and only as one of the self-contained
    media formats of ``FORMAT_WHITELIST``, so a playlist or list of files that points at other media (HLS, concat)
    is never followed, whatever the file is called."""
    return ["ffmpeg", "-nostdin", "-threads", "0", "-protocol_whitelist", "file", "-format_whitelist", FORMAT_WHITELIST,
            "-i", str(audio), "-f", "s16le", "-ac", "1", "-acodec", "pcm_s16le", "-ar", str(_SAMPLE_RATE), "-"]


def to_ms(seconds: float) -> int:
    """Whole milliseconds, as ``srt_time`` rounds them, never negative and never more than 99:59:59,999."""
    return min(max(0, round(seconds * 1000)), _MAX_MILLISECONDS)


def ms_time(milliseconds: int) -> str:
    """``HH:MM:SS,mmm`` from whole milliseconds, never negative and never more than 99:59:59,999: the one formatter under
    both writers."""
    milliseconds = min(max(0, milliseconds), _MAX_MILLISECONDS)
    hours, rest = divmod(milliseconds, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"


def srt_time(seconds: float) -> str:
    """``HH:MM:SS,mmm`` from seconds, in whole milliseconds, never negative and never more than 99:59:59,999."""
    return ms_time(to_ms(seconds))


def srt_block(number: int, start: float, end: float, text: str) -> str:
    """One caption in the shape ``parse_srt`` reads: its number, the time line, the text and a blank line. A caption
    never ends before it starts (the tool reads that as a damaged file)."""
    return f"{number}\n{srt_time(start)} --> {srt_time(max(start, end))}\n{text}\n\n"


def short_block(number: int, start_ms: int, end_ms: int, lines: tuple[str, ...]) -> str:
    """One short subtitle in the same shape, from whole milliseconds and one or two lines (each already ``clean_text``)."""
    if not 1 <= len(lines) <= 2:
        raise ValueError("a subtitle has one or two lines")
    return f"{number}\n{ms_time(start_ms)} --> {ms_time(end_ms)}\n" + "\n".join(lines) + "\n\n"


def clean_text(text: str) -> str:
    """The words on one line: every run of white space, newlines included, becomes one space. A caption's text with a
    blank line in it would end the caption early in the file; empty after this means there is nothing to write."""
    return " ".join(text.split())


# -- the short lines (design 2026-11-26, section 2) -----------------------------------------------------------------
# Standard library only, like the rest of the top level: the tool's tests call ``short_lines`` directly. A caption is
# ``(start, end, text, words)`` in seconds and a word ``(start, end, text)``. Every number below is the design's.

_MAX_SPAN_MS = 7000  # a subtitle's spoken span (my call: Netflix states no maximum)
_CUT_PAUSE_MS = 500  # a pause this long is a place to cut
_CLOSE_PAUSE_MS = 1000  # a pause this long ends a subtitle
_LINGER_MS = 500  # stays this long after the speech where the silence allows
_MIN_STAY_MS = 830  # 20 frames at 24 fps
_MS_PER_CHARACTER = 50  # 20 characters a second
_MAX_STAY_MS = 7500
_GAP_MS = 84  # 2 frames at 24 fps (83 1/3 ms), rounded up
_SENTENCE_MARKS = ".?!…。？！"
_CLAUSE_MARKS = ",;:、，；："
_CLOSERS = "\"'”’)]」』"


class ShortLinesError(Exception):
    """A rule or the final check failed: no short lines for this run (the long captions are kept instead)."""


@dataclass(frozen=True)
class Subtitle:
    start_ms: int
    end_ms: int
    lines: tuple[str, ...]


def line_limit(language: str | None) -> int:
    """13 characters a line for Japanese, 16 for Chinese, 42 for everything else."""
    if language == "ja":
        return 13
    if language in ("zh", "yue"):
        return 16
    return 42


def word_mark(text: str) -> str | None:
    """``"sentence"`` when the word ends in ``. ? ! …`` or ``。？！``, ``"clause"`` when it ends in ``, ; :`` or ``、，；：``,
    after any closing quotes or brackets (and white space); None otherwise."""
    end = len(text)
    while end and (text[end - 1].isspace() or text[end - 1] in _CLOSERS):
        end -= 1
    last = text[end - 1] if end else ""
    if last and last in _SENTENCE_MARKS:
        return "sentence"
    if last and last in _CLAUSE_MARKS:
        return "clause"
    return None


def repair_end(start_ms: int, end_ms: int, limit_ms: int) -> int:
    """A subtitle that ends no later than it starts gets ``start_ms + 1`` when that still ends at or before ``limit_ms``
    (the next subtitle's start, or the audio's last millisecond for the very last one); otherwise it is left as it is,
    for the check to refuse."""
    if end_ms > start_ms or start_ms + 1 > limit_ms:
        return end_ms
    return start_ms + 1


class _Words:
    """One caption's words, ready for cutting: texts, times in whole milliseconds, marks (2 sentence, 1 clause, 0 none),
    and prefix sums that give the length of ``clean_text`` of any run of words in constant time:
    ``length(first..last) = after[last] - before[first]``."""

    def __init__(self, caption) -> None:
        start, end, text, words = caption
        low, high = to_ms(start), to_ms(end)
        texts: list[str] = []
        starts: list[int] = []
        ends: list[int] = []
        pending = ""  # white space that belongs to the next word with text
        for word_start, word_end, word_text in words:
            if not word_text.strip():
                pending += word_text
                continue
            word_start = min(max(to_ms(word_start), low), high)  # clamped to the caption
            word_end = max(min(max(to_ms(word_end), low), high), word_start)
            texts.append(pending + word_text)
            starts.append(word_start)
            ends.append(word_end)
            pending = ""
        if not texts:
            raise ShortLinesError("a caption has no word with text")
        texts[-1] += pending  # white space after the last word with text goes to it
        if clean_text("".join(texts)) != clean_text(text):
            raise ShortLinesError("a caption's words do not join to its text")
        for number in range(len(texts)):  # a word of zero length, one after another in order
            if starts[number] == ends[number]:
                if number:
                    starts[number] = ends[number] = ends[number - 1]
                elif len(texts) > 1:
                    starts[0] = ends[0] = starts[1]
        self.texts, self.starts, self.ends = texts, starts, ends
        self.marks = [{"sentence": 2, "clause": 1}.get(word_mark(word), 0) for word in texts]
        self.before: list[int] = []
        self.after: list[int] = []
        core = gaps = 0
        for number, word in enumerate(texts):
            self.before.append(core + gaps)
            core += len(clean_text(word))
            self.after.append(core + gaps)
            if number + 1 < len(texts) and (word[-1].isspace() or texts[number + 1][0].isspace()):
                gaps += 1  # one space between two words that have white space between them

    def length(self, first: int, last: int) -> int:
        """``len(clean_text("".join(texts[first:last + 1])))``."""
        return self.after[last] - self.before[first]

    def span(self, first: int, stop: int) -> int:
        return max(self.ends[first:stop]) - min(self.starts[first:stop])

    def line_fits(self, first: int, last: int, limit: int) -> bool:
        """The run is one line of ``limit`` characters at most, or some word boundary gives two such lines."""
        base = self.before[first]
        if self.after[last] - base <= limit:
            return True
        top = bisect.bisect_right(self.after, limit + base, first, last + 1) - 1  # the longest first line
        return top >= first and top < last and self.after[last] - self.before[top + 1] <= limit

    def fits(self, first: int, stop: int, limit: int) -> bool:
        """Step 2: a single word always fits; a run fits when it is short enough and spoken in 7 seconds at most."""
        return stop - first == 1 or (self.span(first, stop) <= _MAX_SPAN_MS and self.line_fits(first, stop - 1, limit))

    def cut_point(self, first: int, stop: int, limit: int) -> int | None:
        """Where a run that held ``first..stop - 2`` and could not take word ``stop - 1`` is cut: the last word of the
        first part. Of sentence end, clause end, pause of 0.5 s or more and any boundary, the highest class that has a
        boundary leaving two words or more and a third of a line or more before it; in it, the latest."""
        found: dict[int, int] = {}
        for last in range(stop - 3, first, -1):  # after word ``last``, with a word after it inside the run
            if 3 * self.length(first, last) < limit:
                break  # the boundaries before it are shorter still
            mark = self.marks[last]
            kind = 3 if mark == 2 else 2 if mark == 1 else 1 if self.starts[last + 1] - self.ends[last] >= _CUT_PAUSE_MS else 0
            if kind not in found:
                found[kind] = last
                if kind == 3:
                    break
        return found[max(found)] if found else None

    def pieces(self, limit: int) -> list[tuple[int, int, bool]]:
        """The subtitles of this caption as ``(first, stop, closed_by_rule)``, steps 3 to 5."""
        count = len(self.texts)
        pieces: list[tuple[int, int, bool]] = []
        first = word = 0
        low = high = 0
        while word < count:
            if word == first:
                low, high = self.starts[word], self.ends[word]
            else:
                new_low, new_high = min(low, self.starts[word]), max(high, self.ends[word])
                if new_high - new_low > _MAX_SPAN_MS or not self.line_fits(first, word, limit):  # it must cut
                    cut = self.cut_point(first, word + 1, limit)
                    if cut is None:  # no boundary qualifies: close as it is, the word that did not fit starts the next
                        pieces.append((first, word, False))
                        first = word
                    else:
                        pieces.append((first, cut + 1, False))
                        first = cut + 1
                        low, high = min(self.starts[first:word]), max(self.ends[first:word])
                    continue
                low, high = new_low, new_high
            if (self.marks[word] == 2 and self.length(first, word) >= limit) or (
                    word + 1 < count and self.starts[word + 1] - self.ends[word] >= _CLOSE_PAUSE_MS):  # must close
                pieces.append((first, word + 1, True))
                first = word + 1
            word += 1
        if first < count:
            pieces.append((first, count, False))
        self._last_alone(pieces, limit)
        return self._join_instants(pieces, limit)

    def _last_alone(self, pieces: list, limit: int) -> None:
        """Step 4: the caption's last subtitle is one word and the one before holds three or more: the last word of the
        one before moves in, if both still fit and a rule to close did not end the one before."""
        if len(pieces) < 2:
            return
        first, stop, closed = pieces[-1]
        before_first, before_stop, before_closed = pieces[-2]
        if (stop - first == 1 and before_stop - before_first >= 3 and not before_closed
                and self.fits(before_first, before_stop - 1, limit) and self.fits(before_stop - 1, stop, limit)):
            pieces[-2] = (before_first, before_stop - 1, False)
            pieces[-1] = (before_stop - 1, stop, closed)

    def _join_instants(self, pieces: list, limit: int) -> list[tuple[int, int, bool]]:
        """Step 5: a subtitle whose words are all at one instant joins the one before it (the one after it when it is the
        caption's first), when the joined one still fits and no rule to close separated them."""
        joined: list[tuple[int, int, bool]] = []
        number = 0
        while number < len(pieces):
            first, stop, closed = pieces[number]
            if self.span(first, stop) == 0:
                if joined:
                    before_first, _, before_closed = joined[-1]
                    if not before_closed and self.fits(before_first, stop, limit):
                        joined[-1] = (before_first, stop, closed)
                        number += 1
                        continue
                elif number + 1 < len(pieces) and not closed:
                    _, next_stop, next_closed = pieces[number + 1]
                    if self.fits(first, next_stop, limit):
                        pieces[number + 1] = (first, next_stop, next_closed)
                        number += 1
                        continue
            joined.append(pieces[number])
            number += 1
        return joined

    def lines(self, first: int, stop: int, limit: int) -> tuple[str, ...]:
        """Step 6: one line when the subtitle is a single word or fits one line; else the best word boundary."""
        if stop - first == 1 or self.length(first, stop - 1) <= limit:
            return (clean_text("".join(self.texts[first:stop])),)
        options = []  # (boundary, top length, bottom length): the bottom line starts at word ``boundary``
        for boundary in range(first + 1, stop):
            top, bottom = self.length(first, boundary - 1), self.length(boundary, stop - 1)
            if top <= limit and bottom <= limit:
                options.append((boundary, top, bottom))
        if not options:
            raise ShortLinesError("no two lines hold a subtitle")
        options = [option for option in options if option[0] - first >= 3] or options  # not one or two words on top
        options = [option for option in options if self.marks[option[0] - 1]
                   and 2 * min(option[1], option[2]) >= max(option[1], option[2])] or options  # after punctuation
        boundary = min(options, key=lambda option: (abs(option[1] - option[2]), option[1] > option[2], -option[0]))[0]
        return (clean_text("".join(self.texts[first:boundary])), clean_text("".join(self.texts[boundary:stop])))


def short_lines(captions, language: str | None, audio_end: float) -> list[Subtitle]:
    """Subtitles of one or two short lines from the captions' words (design section 2). Raises ``ShortLinesError`` when
    a rule or the final check fails, never giving part of a file. ``audio_end`` is the audio's length in seconds."""
    limit = line_limit(language)
    audio_last = min(math.floor(audio_end * 1000), _MAX_MILLISECONDS)  # the audio's last whole millisecond
    # (start_ms, last_ms, characters, lines, caption number, the words as the engine wrote them)
    made: list[tuple[int, int, int, tuple[str, ...], int, str]] = []
    wanted: list[str] = []  # each used caption's text, for the check
    for caption in captions:
        if not clean_text(caption[2]):
            continue  # the helper writes no caption for it
        words = _Words(caption)
        wanted.append(clean_text(caption[2]))
        for first, stop, _ in words.pieces(limit):
            made.append((min(words.starts[first:stop]), max(words.ends[first:stop]), words.length(first, stop - 1),
                         words.lines(first, stop, limit), len(wanted) - 1, "".join(words.texts[first:stop])))
    subtitles: list[Subtitle] = []
    for number, (start, last, characters, lines, _, _) in enumerate(made):
        following = made[number + 1][0] if number + 1 < len(made) else None
        upper = audio_last if following is None else following - _GAP_MS
        end = max(last, min(max(last + _LINGER_MS, start + _MIN_STAY_MS, start + characters * _MS_PER_CHARACTER),
                            start + _MAX_STAY_MS, upper))
        subtitles.append(Subtitle(start, repair_end(start, end, audio_last if following is None else following), lines))
    _check(made, subtitles, wanted, audio_last)
    return subtitles


def _check(made, subtitles: list[Subtitle], wanted: list[str], audio_last: int) -> None:
    """On the milliseconds that will be written: each caption's subtitles give its text, every end is after its start,
    each ends at or before the next starts, and the last ends within the audio."""
    joined: list[list[str]] = [[] for _ in wanted]
    for (_, _, _, lines, caption, raw), subtitle in zip(made, subtitles):
        joined[caption].append(raw)
        if "".join("".join(lines).split()) != "".join(raw.split()):
            raise ShortLinesError("the lines of a subtitle do not hold its words")
        if not 0 <= subtitle.start_ms < subtitle.end_ms:
            raise ShortLinesError("a subtitle has no time")
    if [clean_text("".join(parts)) for parts in joined] != wanted:
        raise ShortLinesError("the subtitles of a caption do not give its text")
    for before, after in zip(subtitles, subtitles[1:]):
        if before.end_ms > after.start_ms:
            raise ShortLinesError("a subtitle ends after the next one starts")
    if subtitles and subtitles[-1].end_ms > audio_last:
        raise ShortLinesError("the last subtitle ends after the audio")


# -- decoding ------------------------------------------------------------------------------------------------------


def decode_audio(audio: Path) -> bytes:
    """The audio as 16 kHz mono 16-bit samples, in memory. FFmpeg's errors go nowhere (they can hold a stranger's file
    name or tags); a failure to start it, a non-zero exit or no samples at all is a ``DecodeError``."""
    try:
        done = subprocess.run(ffmpeg_command(audio), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    except OSError as error:
        raise DecodeError(f"ffmpeg could not be started ({type(error).__name__})") from None
    if done.returncode != 0:
        raise DecodeError(f"ffmpeg exited with code {done.returncode}")
    if not done.stdout:
        raise DecodeError("ffmpeg gave no samples")
    return done.stdout


# -- the engine ----------------------------------------------------------------------------------------------------


def _fail(code: int) -> int:
    """Put the error being handled on stderr (kept in the run folder, never shown) and give the exit code."""
    traceback.print_exc()
    return code


def _diagnose() -> None:
    """Put the error being handled on stderr for diagnosis, best effort: where the failure it reports is optional (the
    short lines), a stderr that cannot be written (a full disk) must not turn it into a failed run."""
    try:
        traceback.print_exc()
    except Exception:
        pass


def _clean_exit() -> int:
    """Flush, then leave without Python's own teardown of the graphics libraries (the usual place for a slow or crashing
    exit to turn finished work into a false failure)."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    os._exit(0)
    return 0  # not reached; ``os._exit`` ends the process (tests replace it)


def _device_from_environment() -> str | None:
    """``gpu`` or ``cpu`` exactly as the tool wrote it into ``TRANSCRIPT_SHELF_DEVICE``; None for anything else."""
    value = os.environ.get(DEVICE_VARIABLE)
    return value if value in DEVICES else None


def _load_model(faster_whisper, device: str):
    """The model from the folder beside the helper's working folder, on the device the tool named, never on the engine's
    own choice (its default ``"auto"`` would fall back to the processor silently). ``gpu``: ``device="cuda"`` with
    ``compute_type="default"`` and half the processors for ``cpu_threads``, what Buzz passed
    (buzz/transcriber/whisper_file_transcriber.py, v1.4.5, lines 341-347). ``cpu``: ``device="cpu"`` with
    ``compute_type="int8"`` and the same ``cpu_threads`` (design 2026-11-20, section 4)."""
    threads = max(1, (os.cpu_count() or 2) // 2)
    if device == "cpu":
        return faster_whisper.WhisperModel(str(Path.cwd() / "model"), device="cpu", compute_type="int8",
                                           cpu_threads=threads)
    return faster_whisper.WhisperModel(str(Path.cwd() / "model"), device="cuda", compute_type="default",
                                       cpu_threads=threads)


def main(argv: list[str] | None = None) -> int:
    # The tool sets this for every program it starts and this one inherits it; repeated so a run by hand is the same. This
    # file starts one program by its bare name (FFmpeg, ``decode_audio``), and Windows must not look for it in the current
    # folder (it never imports the tool's ``proc``: it runs under the engine's own Python).
    os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
    args = parse_args(sys.argv[1:] if argv is None else argv)
    device = _device_from_environment()
    if device is None:  # the tool always names it; anything else is a wrong call, answered before the engine is touched
        print(DEVICE_USAGE, file=sys.stderr)
        return EXIT_USAGE
    if not args.self_check and any(os.path.lexists(args.out_dir / name) for name in OUTPUT_NAMES):
        print(OUTPUT_USAGE, file=sys.stderr)  # a run by hand never overwrites an earlier run's files (engine.err is fine)
        return EXIT_USAGE
    os.environ["HF_HUB_OFFLINE"] = "1"  # the tool sets both too; repeated so a run by hand is the same
    os.environ["ORT_DISABLE_TELEMETRY"] = "1"
    try:
        import onnxruntime

        # ONNX Runtime reports usage by default, and the ORT_DISABLE_TELEMETRY variable above does nothing in the
        # pinned 1.31.1 (the string is in neither onnxruntime_pybind11_state.pyd nor onnxruntime.dll), so this call is
        # what turns it off. It comes before faster_whisper is imported and before any session or model exists.
        # Pinned source, onnxruntime 1.31.1: onnxruntime/__init__.py lines 26-55 import ``disable_telemetry_events``
        # (line 54) from onnxruntime.capi._pybind_state, whose last line (32) is ``from .onnxruntime_pybind11_state
        # import *``: the function is the compiled module's. One start-up event may fire before the call can run.
        onnxruntime.disable_telemetry_events()
    except Exception:
        return _fail(EXIT_ENGINE)
    if args.self_check:
        return _self_check(device)
    return _transcribe(args, device)


def _self_check(device: str) -> int:
    """Task 3's contract: 0 when the engine imports, the model loads on the device the tool named and one block of zeros
    (30 s of silence through the model's own feature extractor) encodes; 30 for any failure on the way."""
    try:
        import numpy
        import faster_whisper

        model = _load_model(faster_whisper, device)
        silence = numpy.zeros(_SAMPLE_RATE * _BLOCK_SECONDS, dtype=numpy.float32)
        model.encode(model.feature_extractor(silence)[:, :_BLOCK_FRAMES])
    except Exception:
        return _fail(EXIT_ENGINE)
    return _clean_exit()


def _transcribe(args: Args, device: str) -> int:
    try:
        import numpy
        import faster_whisper
    except Exception:
        return _fail(EXIT_ENGINE)
    try:
        pcm = decode_audio(args.audio)
    except DecodeError:
        return _fail(EXIT_AUDIO)
    try:
        samples = numpy.frombuffer(pcm[:len(pcm) // 2 * 2], numpy.int16).astype(numpy.float32) / 32768.0
        model = _load_model(faster_whisper, device)
        # Buzz's batched faster-whisper call passes exactly these (buzz/transcriber/whisper_file_transcriber.py, v1.4.5,
        # lines 351-362): temperature 0 on Windows, the word list as the prompt, the language left to be detected,
        # no_speech_threshold 0.4, task "transcribe", and log_progress (only a progress bar on stderr, left out), except
        # that word_timestamps is on here (Buzz leaves it off): the short subtitle lines are built from the words' times
        # (design 2026-11-26; measured +10% to +12% time, the spoken text identical, each caption's start and end moved
        # to its first and last word). It passes no batch_size, VAD or other setting, so faster-whisper's own defaults
        # apply (batch_size 8 and its speech filter in 1.2.1) and none is added here.
        segments, info = faster_whisper.BatchedInferencePipeline(model=model).transcribe(
            samples, temperature=0, initial_prompt=args.word_list or None, language=None, no_speech_threshold=0.4,
            task="transcribe", word_timestamps=True)
        segments = iter(segments)  # lazy: the engine does its work as the captions are asked for
    except Exception:
        return _fail(EXIT_ENGINE)
    final = args.out_dir / CAPTIONS_NAME
    part = args.out_dir / PART_NAME
    try:
        handle = open(part, "w", encoding="utf-8", newline="\n")
    except OSError:
        return _fail(EXIT_OTHER)
    collected: list | None = []  # each caption written, with its words; None once collecting failed for one of them
    with handle:
        written = 0
        while True:
            try:
                segment = next(segments)
            except StopIteration:
                break
            except Exception:  # the engine failed: before the first caption it is the engine or the card
                return _fail(EXIT_OTHER if written else EXIT_ENGINE)
            text = clean_text(segment.text)
            if not text:
                continue
            if collected is not None:
                try:  # optional: a failure here only turns the short lines off for this run, never fails the caption
                    collected.append((float(segment.start), float(segment.end), str(segment.text),
                                      [(float(word.start), float(word.end), str(word.word)) for word in segment.words]))
                except Exception:
                    _diagnose()
                    collected = None
            try:
                written += 1
                handle.write(srt_block(written, segment.start, segment.end, text))
                handle.flush()
                print(progress_line(segment.end, info.duration), flush=True)  # after the caption is in the file
            except Exception:
                return _fail(EXIT_OTHER)
    if collected:
        _write_subtitles(args.out_dir, collected, info)  # before captions.srt is in its place; never fails the run
    try:
        os.replace(part, final)
    except OSError:
        return _fail(EXIT_OTHER)
    return _clean_exit()


def _write_subtitles(out_dir: Path, captions: list, info) -> None:
    """Build, write and rename ``subtitles.srt`` (design section 1). Any failure on the way closes and removes
    ``subtitles.srt.part``, the close and the removal each on their own and best effort (a file left behind is ignored:
    the tool never reads a ``.part`` file), and returns: the run goes on with the long captions alone."""
    part = out_dir / SUBTITLES_PART_NAME
    handle = None
    try:
        subtitles = short_lines(captions, info.language, info.duration)
        if not subtitles:
            return
        handle = open(part, "w", encoding="utf-8", newline="\n")
        for number, subtitle in enumerate(subtitles, start=1):
            handle.write(short_block(number, subtitle.start_ms, subtitle.end_ms, subtitle.lines))
        handle.close()
        handle = None
        os.replace(part, out_dir / SUBTITLES_NAME)
        return
    except Exception:
        _diagnose()
    if handle is not None:
        try:
            handle.close()
        except Exception:
            pass
    try:
        os.remove(part)
    except Exception:
        pass


if __name__ == "__main__":
    sys.exit(main())
