"""The engine helper: speech to a caption file, run by the tool as ``<engine>\\python\\python.exe -I engine_helper.py``.

    engine_helper.py <audio> <out dir> <word list>     transcribe, report progress, write <out dir>\\captions.srt
    engine_helper.py --self-check                      load the engine and the model, encode one block, exit

Both need ``STUDY_TRANSCRIBER_DEVICE`` in the environment, ``gpu`` or ``cpu``: the tool sets it on every run (a missing or
other value is a wrong call and exits 2 before anything of the engine is imported). ``gpu`` loads the model on the graphics
card; ``cpu`` loads it on the processor with ``compute_type="int8"``.

It prints one JSON line per caption on stdout (``{"at": 9.5, "of": 886.9}``, seconds), the tool's only sign of
life, and writes ``captions.srt.part`` beside it, renaming it to ``captions.srt`` when every caption is in. What it
says on stderr is for diagnosis only and is never shown. Exit codes: 0 done; 2 wrong arguments; 30 the engine or
the graphics card (any failure from the engine's import to the first caption, and any self-check failure); 31 the
audio could not be decoded; 1 anything else.

It runs under the engine's own Python, where the tool's package is not installed, so it imports the standard library
only at the top and never imports ``study_transcriber``; the engine (``numpy``, ``onnxruntime``, ``faster_whisper``) is
imported inside the functions that need it, so the tool's tests can import this module without the engine.
"""

import json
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
DEVICE_VARIABLE = "STUDY_TRANSCRIBER_DEVICE"
DEVICES = ("gpu", "cpu")
DEVICE_USAGE = f"usage: set {DEVICE_VARIABLE} to gpu or cpu"
SELF_CHECK_FLAG = "--self-check"
PART_NAME = "captions.srt.part"
CAPTIONS_NAME = "captions.srt"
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


def srt_time(seconds: float) -> str:
    """``HH:MM:SS,mmm``, in whole milliseconds, never negative and never more than 99:59:59,999."""
    milliseconds = min(max(0, round(seconds * 1000)), _MAX_MILLISECONDS)
    hours, rest = divmod(milliseconds, 3_600_000)
    minutes, rest = divmod(rest, 60_000)
    secs, millis = divmod(rest, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"


def srt_block(number: int, start: float, end: float, text: str) -> str:
    """One caption in the shape ``parse_srt`` reads: its number, the time line, the text and a blank line. A caption
    never ends before it starts (the tool reads that as a damaged file)."""
    return f"{number}\n{srt_time(start)} --> {srt_time(max(start, end))}\n{text}\n\n"


def clean_text(text: str) -> str:
    """The words on one line: every run of white space, newlines included, becomes one space. A caption's text with a
    blank line in it would end the caption early in the file; empty after this means there is nothing to write."""
    return " ".join(text.split())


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
    """``gpu`` or ``cpu`` exactly as the tool wrote it into ``STUDY_TRANSCRIBER_DEVICE``; None for anything else."""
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
    args = parse_args(sys.argv[1:] if argv is None else argv)
    device = _device_from_environment()
    if device is None:  # the tool always names it; anything else is a wrong call, answered before the engine is touched
        print(DEVICE_USAGE, file=sys.stderr)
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
        # no_speech_threshold 0.4, task "transcribe", word_timestamps off, and log_progress (only a progress bar on
        # stderr, left out). It passes no batch_size, VAD or other setting, so faster-whisper's own defaults apply
        # (batch_size 8 and its speech filter in 1.2.1) and none is added here.
        segments, info = faster_whisper.BatchedInferencePipeline(model=model).transcribe(
            samples, temperature=0, initial_prompt=args.word_list or None, language=None, no_speech_threshold=0.4,
            task="transcribe", word_timestamps=False)
        segments = iter(segments)  # lazy: the engine does its work as the captions are asked for
    except Exception:
        return _fail(EXIT_ENGINE)
    final = args.out_dir / CAPTIONS_NAME
    part = args.out_dir / PART_NAME
    try:
        handle = open(part, "w", encoding="utf-8", newline="\n")
    except OSError:
        return _fail(EXIT_OTHER)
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
            try:
                written += 1
                handle.write(srt_block(written, segment.start, segment.end, text))
                handle.flush()
                print(progress_line(segment.end, info.duration), flush=True)  # after the caption is in the file
            except Exception:
                return _fail(EXIT_OTHER)
    try:
        os.replace(part, final)
    except OSError:
        return _fail(EXIT_OTHER)
    return _clean_exit()


if __name__ == "__main__":
    sys.exit(main())
