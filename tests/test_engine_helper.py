"""The engine helper (``engine_helper.py``): its pure parts, and ``main`` run against fake engine modules.

The real engine (numpy, onnxruntime, faster_whisper) is never imported here: ``tests/fakes/engine_modules`` holds
stand-ins that record what the helper does with them, in order. ``main`` ends by calling ``os._exit``, which would
end the test run, so the tests that call it in this process replace ``os._exit`` with a function that raises.
"""

import ast
import json
import os
import random
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

import pytest

from transcript_shelf import engine_helper
from transcript_shelf.captions import Cue, parse_srt
from transcript_shelf.engine_helper import (
    Args, DecodeError, ffmpeg_command, main, parse_args, progress_line, srt_block, srt_time,
)

HELPER = Path(engine_helper.__file__)
MODULES = Path(__file__).parent / "fakes" / "engine_modules"
FAKE_NAMES = ("onnxruntime", "numpy", "faster_whisper", "fake_record")


# -- the pure parts ---------------------------------------------------------------------------------------------


def test_helper_progress_line_shape():
    assert progress_line(9.1234567, 14.0) == '{"at": 9.123, "of": 14.0}'
    assert json.loads(progress_line(0, 20.5)) == {"at": 0, "of": 20.5}
    assert list(json.loads(progress_line(1.5, 2.5))) == ["at", "of"]
    assert "\n" not in progress_line(1.5, 2.5)


def test_ffmpeg_command_is_the_designs_flags_and_nothing_else():
    audio = Path(r"C:\runs\a b\talk.mp3")
    assert ffmpeg_command(audio) == [
        "ffmpeg", "-nostdin", "-threads", "0", "-protocol_whitelist", "file", "-format_whitelist",
        "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,aac,ogg,flac,avi,asf", "-i", str(audio), "-f", "s16le", "-ac",
        "1", "-acodec", "pcm_s16le", "-ar", "16000", "-"]  # the whitelists come before the input


def test_ffmpeg_reads_a_playlist_or_a_list_of_files_as_nothing(tmp_path):
    """With the real FFmpeg: the helper's command refuses a playlist or concat file that points at other media (and a
    plain command would read it), so a dropped manifest can never pull other files into a transcript."""
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg is not installed here")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=1",
                    str(tmp_path / "secret.mp3")], check=True)
    for name, text in (("a.m3u8", "#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nsecret.mp3\n"
                                  "#EXT-X-ENDLIST\n"), ("b.mp4", "ffconcat version 1.0\nfile secret.mp3\n")):
        manifest = tmp_path / name
        manifest.write_text(text, encoding="utf-8")
        guarded = subprocess.run(ffmpeg_command(manifest), capture_output=True, cwd=tmp_path)
        assert guarded.returncode != 0 and guarded.stdout == b""
        plain = [part for part in ffmpeg_command(manifest) if part not in
                 ("-protocol_whitelist", "file", "-format_whitelist", engine_helper.FORMAT_WHITELIST)]
        assert subprocess.run(plain, capture_output=True, cwd=tmp_path).stdout  # without them it decodes the other file


@pytest.mark.parametrize("name", ["a.m4a", "a.opus", "a.ogg", "a.mp3", "a.flac"])
def test_ffmpeg_reads_each_kind_of_sound_a_download_can_be(tmp_path, name):
    """With the real FFmpeg: a download keeps the sound as the site sent it, so the helper's command reads each kind whole."""
    if not shutil.which("ffmpeg"):
        pytest.skip("FFmpeg is not installed here")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=3", str(tmp_path / name)],
                   check=True)
    done = subprocess.run(ffmpeg_command(tmp_path / name), capture_output=True)
    assert done.returncode == 0 and 2.9 < len(done.stdout) / 2 / 16000 < 3.2  # 16-bit samples, 16,000 a second


def test_parse_args_takes_the_three_positional_arguments_in_order():
    assert parse_args(["a.mp3", "out", "Claude Code, n8n."]) == Args(
        self_check=False, audio=Path("a.mp3"), out_dir=Path("out"), word_list="Claude Code, n8n.")


def test_parse_args_self_check_alone():
    assert parse_args(["--self-check"]) == Args(self_check=True, audio=None, out_dir=None, word_list="")


@pytest.mark.parametrize("word_list", ["", "-x", "--self-check", "--help", "-"])
def test_a_word_list_is_never_read_as_an_option(word_list):
    assert parse_args(["a.mp3", "out", word_list]).word_list == word_list


@pytest.mark.parametrize("argv", [[], ["a.mp3"], ["a.mp3", "out"], ["a", "b", "c", "d"], ["--self-check", "x"],
                                  ["--self-check", "a", "b"], ["--selfcheck"], ["--help"], ["-h"]])
def test_a_wrong_argument_list_exits_2_with_one_line_of_usage(argv, capsys):
    with pytest.raises(SystemExit) as raised:
        parse_args(argv)
    assert raised.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("usage:") and captured.err.count("\n") == 1


@pytest.mark.parametrize("seconds, shown", [
    (0, "00:00:00,000"), (0.0004, "00:00:00,000"), (0.0006, "00:00:00,001"), (3723.004, "01:02:03,004"),
    (59.9996, "00:01:00,000"), (-5, "00:00:00,000"), (-0.0001, "00:00:00,000"), (36000, "10:00:00,000"),
    (359999.999, "99:59:59,999"), (400000, "99:59:59,999"),
])
def test_srt_time(seconds, shown):
    assert srt_time(seconds) == shown


def test_srt_block_has_the_shape_parse_srt_reads():
    block = srt_block(3, 1.5, 4.25, "Hello there.")
    assert block == "3\n00:00:01,500 --> 00:00:04,250\nHello there.\n\n"
    assert parse_srt(block) == [Cue(1.5, 4.25, "Hello there.")]


def test_srt_block_never_ends_before_it_starts():
    assert parse_srt(srt_block(1, 5.0, 4.0, "x")) == [Cue(5.0, 5.0, "x")]


# -- the module's reach -----------------------------------------------------------------------------------------


def test_the_module_imports_only_the_standard_library_at_the_top():
    tree = ast.parse(HELPER.read_text(encoding="utf-8"))
    names = set()
    for node in tree.body:
        if isinstance(node, ast.Import):
            names |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            names.add((node.module or "").split(".")[0])
    assert names and names <= set(sys.stdlib_module_names), names - set(sys.stdlib_module_names)


def test_the_helper_never_imports_the_tools_own_package():
    # It runs under the engine's own Python, where the tool's package is not installed.
    for node in ast.walk(ast.parse(HELPER.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            assert not any(alias.name.split(".")[0] == "transcript_shelf" for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] != "transcript_shelf"


def test_importing_the_module_does_not_import_the_engine():
    code = ("import importlib.util, sys\n"
            "spec = importlib.util.spec_from_file_location('engine_helper', sys.argv[1])\n"
            "spec.loader.exec_module(importlib.util.module_from_spec(spec))\n"
            "print([n for n in ('numpy', 'onnxruntime', 'faster_whisper') if n in sys.modules])\n")
    result = subprocess.run([sys.executable, "-I", "-c", code, str(HELPER)], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "[]"


# -- decoding ---------------------------------------------------------------------------------------------------


class Ran:
    def __init__(self, returncode=0, stdout=b"\x01\x00" * 100, error=None):
        self.returncode, self.stdout, self.error, self.calls = returncode, stdout, error, []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs))
        if self.error:
            raise self.error
        return subprocess.CompletedProcess(command, self.returncode, self.stdout, None)


def test_decode_runs_ffmpeg_with_an_argument_list_and_explicit_handles(monkeypatch):
    ran = Ran()
    monkeypatch.setattr(engine_helper.subprocess, "run", ran)
    assert engine_helper.decode_audio(Path("a.mp3")) == b"\x01\x00" * 100
    [(command, kwargs)] = ran.calls
    assert command == ffmpeg_command(Path("a.mp3"))
    assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["stdout"] == subprocess.PIPE
    assert kwargs["stderr"] == subprocess.DEVNULL and not kwargs.get("shell")
    assert kwargs["creationflags"] == subprocess.CREATE_NO_WINDOW


@pytest.mark.parametrize("ran", [Ran(returncode=1), Ran(error=FileNotFoundError("no ffmpeg")), Ran(stdout=b"")],
                         ids=["non-zero exit", "cannot start", "no samples"])
def test_decode_failures_are_one_kind_of_error(monkeypatch, ran):
    monkeypatch.setattr(engine_helper.subprocess, "run", ran)
    with pytest.raises(DecodeError):
        engine_helper.decode_audio(Path("a.mp3"))


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs the real ffmpeg, which the tool requires too")
def test_the_real_ffmpeg_accepts_the_command_and_gives_16k_mono_samples(tmp_path):
    clip = tmp_path / "tone.wav"
    with wave.open(str(clip), "wb") as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\x10\x00\x20\x00" * 8000)  # one second, stereo
    samples = engine_helper.decode_audio(clip)
    assert abs(len(samples) - 16000 * 2) < 2000  # one second of 16 kHz, 16-bit, mono


# -- main, against the fake engine modules ----------------------------------------------------------------------


class Exited(BaseException):
    """What the replaced ``os._exit`` raises, so the test can see the code without ending the run."""

    def __init__(self, code):
        self.code = code


@pytest.fixture
def engine(tmp_path, monkeypatch):
    """The fake engine modules on the path (and gone again afterwards), an order log, the working folder set to a
    temporary one, and ``os._exit`` replaced. ``engine.run(argv)`` gives the exit code ``main`` ends with."""
    saved = {name: sys.modules.pop(name) for name in FAKE_NAMES if name in sys.modules}
    monkeypatch.syspath_prepend(str(MODULES))
    log = tmp_path / "order.log"
    monkeypatch.setenv("FAKE_ENGINE_ORDER_LOG", str(log))
    monkeypatch.setenv("HF_HUB_OFFLINE", "0")  # so the helper's own setting is what the test sees
    monkeypatch.setenv("ORT_DISABLE_TELEMETRY", "0")
    monkeypatch.setenv("TRANSCRIPT_SHELF_DEVICE", "gpu")  # the tool sets it on every run; a test changes it where it matters
    work = tmp_path / "engine-folder"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(engine_helper, "decode_audio", lambda audio: b"\x01\x00" * 16000)

    def fake_exit(code):
        raise Exited(code)

    monkeypatch.setattr(os, "_exit", fake_exit)

    class Run:
        out_dir = tmp_path / "out"
        audio = tmp_path / "talk.mp3"
        work_dir = work

        def run(self, argv=None):
            self.out_dir.mkdir(exist_ok=True)
            try:
                return main(["talk.mp3", str(self.out_dir), "Claude Code."] if argv is None else argv)
            except Exited as done:
                return done.code

        def events(self):
            return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

        def calls(self, prefix):
            return [json.loads(event[len(prefix):]) for event in self.events() if event.startswith(prefix)]

    yield Run()
    for name in FAKE_NAMES:
        sys.modules.pop(name, None)
    sys.modules.update(saved)


def test_helper_disables_telemetry_before_any_session(engine):
    # The security plan rests on this order: the call comes after onnxruntime's import, and before the engine that
    # makes sessions is imported or a model is loaded. Removing the call, or moving it later, fails this test.
    assert engine.run() == 0
    events = engine.events()
    assert events.count("onnxruntime.disable_telemetry_events") == 1
    call = events.index("onnxruntime.disable_telemetry_events")
    assert events.index("import onnxruntime") < call
    assert call < events.index("import faster_whisper")
    assert call < min(i for i, event in enumerate(events) if event.startswith("WhisperModel "))


def test_helper_disables_telemetry_before_the_self_check_model_too(engine):
    assert engine.run(["--self-check"]) == 0
    events = engine.events()
    call = events.index("onnxruntime.disable_telemetry_events")
    assert call < events.index("import faster_whisper")
    assert call < min(i for i, event in enumerate(events) if event.startswith("WhisperModel "))


def test_helper_sets_the_offline_and_telemetry_variables_itself(engine):
    assert engine.run() == 0
    assert os.environ["HF_HUB_OFFLINE"] == "1" and os.environ["ORT_DISABLE_TELEMETRY"] == "1"


def test_helper_writes_part_then_renames(engine, monkeypatch):
    real_replace, replaced = os.replace, []
    part_when_progress = []
    real_progress = engine_helper.progress_line

    def spy_replace(src, dst):
        replaced.append((Path(src), Path(dst), Path(src).read_text(encoding="utf-8"), Path(dst).exists()))
        real_replace(src, dst)

    def spy_progress(at, of):
        part_when_progress.append((engine.out_dir / "captions.srt.part").read_text(encoding="utf-8"))
        return real_progress(at, of)

    with monkeypatch.context() as spying:
        spying.setattr(os, "replace", spy_replace)
        spying.setattr(engine_helper, "progress_line", spy_progress)
        assert engine.run() == 0
    assert [(src.name, dst.name) for src, dst, _, _ in replaced] == [
        ("subtitles.srt.part", "subtitles.srt"), ("captions.srt.part", "captions.srt")]  # the short lines go first
    src, dst, text_then, existed = replaced[1]
    assert existed is False
    final = (engine.out_dir / "captions.srt").read_bytes().decode("utf-8")
    assert final == text_then and not (engine.out_dir / "captions.srt.part").exists()
    assert not final.startswith("﻿") and "\r" not in final
    assert parse_srt(final) == [Cue(0.0, 4.0, "Hello and welcome."),
                                Cue(4.0, 9.5, "Today we use Claude Code to build a small tool.")]
    # Each progress line is printed after its caption is in the file, never before.
    assert [text.count("-->") for text in part_when_progress] == [1, 2]


def test_helper_prints_one_progress_line_per_caption_and_nothing_else(engine, capsys):
    assert engine.run() == 0
    assert capsys.readouterr().out.splitlines() == ['{"at": 4.0, "of": 20.0}', '{"at": 9.5, "of": 20.0}']


def test_helper_flushes_its_output_and_the_part_file_before_it_exits(engine, monkeypatch):
    flushed = []
    monkeypatch.setattr(sys, "stdout", type("Out", (), {"write": lambda self, text: len(text),
                                                         "flush": lambda self: flushed.append("stdout")})())
    monkeypatch.setattr(sys, "stderr", type("Err", (), {"write": lambda self, text: len(text),
                                                         "flush": lambda self: flushed.append("stderr")})())
    assert engine.run() == 0
    assert flushed[-2:] == ["stdout", "stderr"]


def test_helper_with_no_speech_leaves_an_empty_captions_file_and_prints_nothing(engine, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_ENGINE_SEGMENTS", "[]")
    assert engine.run() == 0
    assert (engine.out_dir / "captions.srt").read_bytes() == b"" and capsys.readouterr().out == ""
    assert not (engine.out_dir / "subtitles.srt").exists()  # nothing was said, so there are no short lines to write


def test_helper_skips_an_empty_segment_and_numbers_the_rest_in_order(engine, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_ENGINE_SEGMENTS", json.dumps([[0, 1, "one"], [1, 2, "  \n "], [2, 3, "three"]]))
    assert engine.run() == 0
    text = (engine.out_dir / "captions.srt").read_text(encoding="utf-8")
    assert text.splitlines()[0::4] == ["1", "2"] and parse_srt(text) == [Cue(0.0, 1.0, "one"), Cue(2.0, 3.0, "three")]
    assert len(capsys.readouterr().out.splitlines()) == 2  # the skipped one is not progress


def test_helper_turns_a_segments_inner_blank_lines_into_spaces_so_the_file_stays_whole(engine, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_SEGMENTS", json.dumps([[0, 1, "first\n\nsecond\r\n3\n00:00:01,000 --> 00:00:02,000"]]))
    assert engine.run() == 0
    assert parse_srt((engine.out_dir / "captions.srt").read_text(encoding="utf-8")) == [
        Cue(0.0, 1.0, "first second 3 00:00:01,000 --> 00:00:02,000")]


def test_fuzz_whatever_the_engine_says_the_file_parses_back_to_the_same_words(engine, monkeypatch):
    rng = random.Random(5)
    pieces = ["word", "é中", "\U0001f600", "\n", "\n\n", "\r\n", " ", "\t", "1", "-->", "00:00:01,000 --> 00:00:02,000",
              "\x85", "\u2028", "\ufeff", "x" * 200]
    slowest = 0.0
    for _ in range(40):
        segments, clock = [], 0.0
        for _ in range(rng.randint(1, 60)):
            text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 8)))
            segments.append([clock, clock + rng.random() * 9, text])
            clock += rng.random() * 12
        monkeypatch.setenv("FAKE_ENGINE_SEGMENTS", json.dumps(segments))
        engine.out_dir.mkdir(exist_ok=True)
        for leftover in list(engine.out_dir.glob("*")):
            leftover.unlink()
        began = time.perf_counter()
        assert engine.run() == 0
        slowest = max(slowest, time.perf_counter() - began)
        expected = [" ".join(text.split()) for _, _, text in segments if text.split()]
        written = (engine.out_dir / "captions.srt").read_text(encoding="utf-8")
        if not expected:
            assert written == ""
        else:
            assert [cue.text for cue in parse_srt(written)] == expected
    print(f"slowest helper run on fuzz: {slowest:.3f} s")
    assert slowest < 2.0


def test_helper_gives_the_engine_the_settings_buzz_passed_and_no_others(engine, monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    assert engine.run() == 0
    [model] = engine.calls("WhisperModel ")
    assert Path(model.pop("path")) == Path.cwd() / "model"  # the model folder beside the helper's working folder
    assert model == {"device": "cuda", "compute_type": "default", "cpu_threads": 8}
    [options] = engine.calls("transcribe ")
    assert options == {"samples": 16000, "temperature": 0, "initial_prompt": "Claude Code.", "language": None,
                       "no_speech_threshold": 0.4, "task": "transcribe", "word_timestamps": True}  # the one new setting
    assert engine.events().index("BatchedInferencePipeline") < engine.events().index(
        next(e for e in engine.events() if e.startswith("transcribe ")))


@pytest.mark.parametrize("cpus, threads", [(16, 8), (8, 4), (2, 1), (1, 1), (None, 1)])
def test_helper_uses_half_the_processors_and_at_least_one(engine, monkeypatch, cpus, threads):
    monkeypatch.setattr(os, "cpu_count", lambda: cpus)
    assert engine.run() == 0
    assert engine.calls("WhisperModel ")[0]["cpu_threads"] == threads


def test_an_empty_word_list_is_no_prompt_at_all(engine):
    assert engine.run(["talk.mp3", str(engine.out_dir), ""]) == 0
    assert engine.calls("transcribe ")[0]["initial_prompt"] is None


def test_helper_decodes_the_audio_it_was_given(engine, monkeypatch):
    seen = []
    monkeypatch.setattr(engine_helper, "decode_audio", lambda audio: seen.append(audio) or b"\x01\x00" * 100)
    assert engine.run() == 0
    assert seen == [Path("talk.mp3")] and engine.calls("transcribe ")[0]["samples"] == 100


def test_helper_drops_an_odd_last_byte_of_audio(engine, monkeypatch):
    monkeypatch.setattr(engine_helper, "decode_audio", lambda audio: b"\x01\x00" * 50 + b"\x01")
    assert engine.run() == 0
    assert engine.calls("transcribe ")[0]["samples"] == 50


# -- the self-check (exit 0, or 30 for any engine or graphics card failure) -----------------------------------------


@pytest.mark.parametrize("fail", ["ort_import", "ort_call", "numpy_import", "fw_import", "model_load", "encode"])
def test_self_check_exit_codes(engine, monkeypatch, fail):
    monkeypatch.setenv("FAKE_ENGINE_FAIL", fail)
    assert engine.run(["--self-check"]) == 30


def test_self_check_passes_with_exit_0_through_the_clean_exit(engine):
    assert engine.run(["--self-check"]) == 0


def test_self_check_encodes_thirty_seconds_of_silence_through_the_models_own_features(engine):
    assert engine.run(["--self-check"]) == 0
    events = engine.events()
    assert "feature_extractor 480000" in events  # 30 s of 16 kHz
    assert events.index("feature_extractor 480000") < events.index("encode")
    assert engine.calls("WhisperModel ")[0]["device"] == "cuda"
    assert not any(event.startswith("transcribe ") for event in events)  # no transcribing, no audio file touched
    assert list(engine.out_dir.parent.glob("out/*")) == []


# -- the exit codes of a real transcription ---------------------------------------------------------------------


@pytest.mark.parametrize("fail", ["ort_import", "ort_call", "numpy_import", "fw_import", "model_load", "before_first"])
def test_an_engine_failure_before_the_first_caption_is_exit_30(engine, monkeypatch, fail):
    monkeypatch.setenv("FAKE_ENGINE_FAIL", fail)
    assert engine.run() == 30
    assert not (engine.out_dir / "captions.srt").exists()


def test_an_engine_failure_after_the_first_caption_is_exit_1(engine, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_ENGINE_FAIL", "after_first")
    assert engine.run() == 1
    assert capsys.readouterr().out == '{"at": 4.0, "of": 20.0}\n'
    assert not (engine.out_dir / "captions.srt").exists()  # an unfinished file is never put in its final place


def test_audio_that_cannot_be_decoded_is_exit_31_and_the_engine_never_loads_a_model(engine, monkeypatch):
    def broken(audio):
        raise DecodeError("no")

    monkeypatch.setattr(engine_helper, "decode_audio", broken)
    assert engine.run() == 31
    assert not any(event.startswith("WhisperModel ") for event in engine.events())


def test_a_problem_writing_the_captions_is_exit_1_not_a_graphics_card_failure(engine):
    (engine.out_dir.parent / "gone").mkdir()
    assert engine.run(["talk.mp3", str(engine.out_dir.parent / "gone" / "no" / "such"), "Claude Code."]) == 1


def test_error_text_goes_to_stderr_only(engine, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_ENGINE_FAIL", "model_load")
    assert engine.run() == 30
    captured = capsys.readouterr()
    assert captured.out == "" and "out of memory" in captured.err


# -- a real process: the real exit codes and the real exit ------------------------------------------------------


# The helper runs as ``python -I helper.py ...`` in the tool; -I also hides PYTHONPATH, so this launcher puts the fake
# modules on the path itself and then runs the helper as the main script.
LAUNCHER = """import runpy, sys
modules, helper = sys.argv[1:3]
sys.path.insert(0, modules)
sys.argv = [helper, *sys.argv[3:]]
runpy.run_path(helper, run_name="__main__")
"""


def run_helper(*args, fail=None, device="gpu"):
    env = {**os.environ}
    env.pop("TRANSCRIPT_SHELF_DEVICE", None)
    if device is not None:
        env["TRANSCRIPT_SHELF_DEVICE"] = device
    if fail:
        env["FAKE_ENGINE_FAIL"] = fail
    return subprocess.run([sys.executable, "-I", "-c", LAUNCHER, str(MODULES), str(HELPER), *args],
                          capture_output=True, text=True, env=env, timeout=60)


def test_a_real_self_check_process_exits_0():
    result = run_helper("--self-check")
    assert (result.returncode, result.stdout) == (0, "")


def test_a_real_self_check_process_exits_30_on_an_engine_failure():
    assert run_helper("--self-check", fail="model_load").returncode == 30


def test_a_real_process_with_wrong_arguments_exits_2():
    result = run_helper("only-one")
    assert result.returncode == 2 and result.stderr.startswith("usage:")


# -- the device: the tool sets TRANSCRIPT_SHELF_DEVICE on every run ----------------------------------------------


@pytest.mark.parametrize("value", [None, "", "GPU", "Cpu", "cuda", "tpu", "gpu ", " cpu", "gpu,cpu", "cpu\n", "0"])
@pytest.mark.parametrize("argv", [None, ["--self-check"]], ids=["transcribe", "self-check"])
def test_helper_device_from_environment_unset_exits_2(engine, monkeypatch, capsys, value, argv):
    if value is None:
        monkeypatch.delenv("TRANSCRIPT_SHELF_DEVICE")
    else:
        monkeypatch.setenv("TRANSCRIPT_SHELF_DEVICE", value)
    assert engine.run(argv) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("usage:") and captured.err.count("\n") == 1
    assert engine.events() == []  # nothing of the engine was imported, no model loaded, no audio decoded
    assert not (engine.out_dir / "captions.srt.part").exists() and not (engine.out_dir / "captions.srt").exists()


@pytest.mark.parametrize("value", [None, "", "tpu", "GPU"])
def test_a_real_process_without_a_valid_device_exits_2(value):
    for args in (("--self-check",), ("talk.mp3", "out", "Claude Code.")):
        result = run_helper(*args, device=value)
        assert result.returncode == 2 and result.stderr.startswith("usage:"), args


@pytest.mark.parametrize("cpus, threads", [(16, 8), (8, 4), (2, 1), (1, 1), (None, 1)])
def test_helper_cpu_loads_int8_on_processor(engine, monkeypatch, cpus, threads):
    """The processor's engine: ``device="cpu"``, ``compute_type="int8"``, half the processors, the same batched pipeline.
    The engine is the fake one: only what the helper asks of it is looked at."""
    monkeypatch.setenv("TRANSCRIPT_SHELF_DEVICE", "cpu")
    monkeypatch.setattr(os, "cpu_count", lambda: cpus)
    assert engine.run() == 0
    [model] = engine.calls("WhisperModel ")
    assert Path(model.pop("path")) == Path.cwd() / "model"
    assert model == {"device": "cpu", "compute_type": "int8", "cpu_threads": threads}
    events = engine.events()
    assert events.index("BatchedInferencePipeline") < events.index(next(e for e in events if e.startswith("transcribe ")))
    [options] = engine.calls("transcribe ")
    assert options == {"samples": 16000, "temperature": 0, "initial_prompt": "Claude Code.", "language": None,
                       "no_speech_threshold": 0.4, "task": "transcribe", "word_timestamps": True}
    assert (engine.out_dir / "captions.srt").is_file()


def test_the_self_check_loads_the_model_on_the_device_the_tool_names(engine, monkeypatch):
    monkeypatch.setenv("TRANSCRIPT_SHELF_DEVICE", "cpu")
    assert engine.run(["--self-check"]) == 0
    assert engine.calls("WhisperModel ")[0]["device"] == "cpu" and engine.calls("WhisperModel ")[0]["compute_type"] == "int8"
    assert "encode" in engine.events()  # the same real encode of one block, on the processor


def test_the_graphics_card_loads_exactly_as_before(engine):
    assert engine.run() == 0
    [model] = engine.calls("WhisperModel ")
    model.pop("path")
    assert model["device"] == "cuda" and model["compute_type"] == "default" and set(model) == {
        "device", "compute_type", "cpu_threads"}


def test_a_failure_on_the_processor_is_still_exit_30_before_the_first_caption(engine, monkeypatch):
    monkeypatch.setenv("TRANSCRIPT_SHELF_DEVICE", "cpu")
    monkeypatch.setenv("FAKE_ENGINE_FAIL", "model_load")
    assert engine.run() == 30


def test_dash_leading_word_list_still_accepted(engine, monkeypatch):
    """The argument list is unchanged by the device variable: a word list that starts with a dash is words, not an option."""
    for device in ("gpu", "cpu"):
        monkeypatch.setenv("TRANSCRIPT_SHELF_DEVICE", device)
        assert parse_args(["a.mp3", "out", "-x"]).word_list == "-x"
        for leftover in list(engine.out_dir.glob("*")):  # a second run in a folder that holds the first's files is refused
            leftover.unlink()
        assert engine.run(["talk.mp3", str(engine.out_dir), "--self-check"]) == 0
        assert engine.calls("transcribe ")[-1]["initial_prompt"] == "--self-check"
    assert parse_args(["--self-check"]).self_check is True
    with pytest.raises(SystemExit):
        parse_args(["a.mp3", "--out", "x"])  # the audio and the out folder are still never option-shaped


# -- the short lines (design 2026-11-26, section 1): subtitles.srt beside captions.srt -----------------------------


# Three captions with their words, the way the real engine gives them (a leading space on each word).
THREE = [
    [0.0, 4.0, "Hello and welcome.", [[0.0, 1.0, " Hello"], [1.0, 2.0, " and"], [2.0, 4.0, " welcome."]]],
    [4.0, 9.5, "Today we use Claude Code.", [[4.0, 5.0, " Today"], [5.0, 5.5, " we"], [5.5, 6.0, " use"],
                                             [6.0, 7.0, " Claude"], [7.0, 9.5, " Code."]]],
    [10.0, 12.0, "Third one.", [[10.0, 11.0, " Third"], [11.0, 12.0, " one."]]],
]
LONG_THREE = "".join(srt_block(number, start, end, text) for number, (start, end, text, _) in enumerate(THREE, 1))
SHORT_THREE = ("1\n00:00:00,000 --> 00:00:04,000\nHello and welcome.\n\n"
               "2\n00:00:04,000 --> 00:00:09,916\nToday we use Claude Code.\n\n"  # 84 ms before the third starts
               "3\n00:00:10,000 --> 00:00:12,500\nThird one.\n\n")  # half a second after its last word, in 20 s of audio


def with_words(monkeypatch, segments=THREE):
    monkeypatch.setenv("FAKE_ENGINE_SEGMENTS", json.dumps(segments))


def only_the_long_captions(engine, capsys, segments=THREE):
    """Exit 0 and the long captions are there whole, no short lines, one progress line per caption."""
    assert (engine.out_dir / "captions.srt").read_bytes().decode("utf-8") == "".join(
        srt_block(number, start, end, text) for number, (start, end, text, *_) in enumerate(segments, 1))
    assert not (engine.out_dir / "subtitles.srt").exists()
    assert len(capsys.readouterr().out.splitlines()) == len(segments)


def test_helper_writes_both_files_and_renames_the_short_lines_first(engine, monkeypatch):
    with_words(monkeypatch)
    real_replace, seen = os.replace, []

    def spy(src, dst):
        seen.append((Path(src).name, Path(dst).name, Path(src).read_bytes().decode("utf-8"),
                     (engine.out_dir / "subtitles.srt").exists(), (engine.out_dir / "captions.srt").exists()))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy)
    assert engine.run() == 0
    assert [(a, b) for a, b, *_ in seen] == [("subtitles.srt.part", "subtitles.srt"),
                                             ("captions.srt.part", "captions.srt")]
    assert seen[0][3:] == (False, False) and seen[1][3:] == (True, False)  # the short lines are in place first
    assert seen[0][2] == SHORT_THREE and seen[1][2] == LONG_THREE
    short = (engine.out_dir / "subtitles.srt").read_bytes()
    assert short.decode("utf-8") == SHORT_THREE and not short.startswith(b"\xef\xbb\xbf") and b"\r" not in short
    assert (engine.out_dir / "captions.srt").read_bytes().decode("utf-8") == LONG_THREE
    assert sorted(path.name for path in engine.out_dir.iterdir()) == ["captions.srt", "subtitles.srt"]  # no .part left
    assert [cue.text for cue in parse_srt(short.decode("utf-8"))] == [text for _, _, text, _ in THREE]


def test_helper_writes_short_lines_from_the_engines_words_in_the_default_run(engine):
    assert engine.run() == 0  # the fake's default captions, with words split evenly out of their text
    cues = parse_srt((engine.out_dir / "subtitles.srt").read_text(encoding="utf-8"))
    assert [cue.text for cue in cues] == ["Hello and welcome.", "Today we use Claude Code to build a small tool."]


def test_helper_asks_the_engine_for_word_times(engine):
    assert engine.run() == 0
    assert engine.calls("transcribe ")[0]["word_timestamps"] is True  # without it the fake (like the engine) gives no words


def test_the_language_the_engine_detected_sets_the_line_limit(engine, monkeypatch):
    words = [[0.0, 0.5, "あいうえおかきくけこさしす"], [0.5, 1.0, "せそたちつてとなにぬねのは"]]
    monkeypatch.setenv("FAKE_ENGINE_SEGMENTS", json.dumps([[0.0, 1.0, "あいうえおかきくけこさしすせそたちつてとなにぬねのは", words]]))
    monkeypatch.setenv("FAKE_ENGINE_LANGUAGE", "ja")
    assert engine.run() == 0
    assert (engine.out_dir / "subtitles.srt").read_text(encoding="utf-8").splitlines()[2:4] == [
        "あいうえおかきくけこさしす", "せそたちつてとなにぬねのは"]  # two lines of 13, no space between


def test_a_failure_collecting_the_words_of_one_caption_between_two_good_ones_keeps_the_long_captions(engine, monkeypatch,
                                                                                                    capsys):
    with_words(monkeypatch)
    monkeypatch.setenv("FAKE_ENGINE_WORDS_FAIL", "2")
    assert engine.run() == 0
    only_the_long_captions(engine, capsys)
    assert not list(engine.out_dir.glob("*.part"))


def test_a_caption_the_engine_gave_no_words_for_keeps_the_long_captions(engine, monkeypatch, capsys):
    segments = [THREE[0], [*THREE[1][:3], None], THREE[2]]
    with_words(monkeypatch, segments)
    assert engine.run() == 0
    only_the_long_captions(engine, capsys, segments)


def test_words_that_do_not_join_to_the_captions_text_keep_the_long_captions(engine, monkeypatch, capsys):
    segments = [THREE[0], [4.0, 9.5, "Today we use Claude Code.", [[4.0, 9.5, " Something else."]]], THREE[2]]
    with_words(monkeypatch, segments)
    assert engine.run() == 0  # the builder's own check refuses the whole file
    only_the_long_captions(engine, capsys, segments)
    assert not list(engine.out_dir.glob("*.part"))


def test_a_failure_building_the_short_lines_keeps_the_long_captions(engine, monkeypatch, capsys):
    with_words(monkeypatch)

    def broken(captions, language, audio_end):
        raise RuntimeError("the builder broke")

    monkeypatch.setattr(engine_helper, "short_lines", broken)
    assert engine.run() == 0
    only_the_long_captions(engine, capsys)
    assert not list(engine.out_dir.glob("*.part"))


def test_a_failure_writing_the_short_lines_keeps_the_long_captions_and_removes_the_part(engine, monkeypatch, capsys):
    with_words(monkeypatch)

    def broken(number, start_ms, end_ms, lines):
        raise OSError("the disk is full")

    monkeypatch.setattr(engine_helper, "short_block", broken)
    assert engine.run() == 0
    only_the_long_captions(engine, capsys)
    assert not list(engine.out_dir.glob("*.part"))


def test_a_failure_renaming_the_short_lines_keeps_the_long_captions_and_removes_the_part(engine, monkeypatch, capsys):
    with_words(monkeypatch)
    real_replace = os.replace

    def replace(src, dst):
        if Path(dst).name == "subtitles.srt":
            raise OSError("another program holds it")
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    assert engine.run() == 0
    only_the_long_captions(engine, capsys)
    assert not list(engine.out_dir.glob("*.part"))


class Unclosable:
    """The short lines' file, which writes but whose close fails (after it has really closed, as a full disk would
    when the last bytes cannot be flushed)."""

    def __init__(self, handle):
        self.handle = handle

    def write(self, text):
        return self.handle.write(text)

    def flush(self):
        self.handle.flush()

    def close(self):
        self.handle.close()
        raise OSError("the close failed")

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.close()


def unclosable_short_part(monkeypatch):
    real_open = open

    def opened(file, *args, **kwargs):
        handle = real_open(file, *args, **kwargs)
        return Unclosable(handle) if Path(file).name == "subtitles.srt.part" else handle

    monkeypatch.setattr(engine_helper, "open", opened, raising=False)


def test_a_failure_closing_the_short_lines_keeps_the_long_captions_and_removes_the_part(engine, monkeypatch, capsys):
    with_words(monkeypatch)
    unclosable_short_part(monkeypatch)
    assert engine.run() == 0
    only_the_long_captions(engine, capsys)
    assert not list(engine.out_dir.glob("*.part"))


def test_a_part_that_can_neither_be_closed_nor_removed_is_left_and_the_run_still_succeeds(engine, monkeypatch, capsys):
    with_words(monkeypatch)
    unclosable_short_part(monkeypatch)
    real_remove = os.remove

    def remove(path, *args, **kwargs):
        if Path(path).name == "subtitles.srt.part":
            raise PermissionError("in use")
        real_remove(path, *args, **kwargs)

    monkeypatch.setattr(os, "remove", remove)
    assert engine.run() == 0
    only_the_long_captions(engine, capsys)  # the tool never reads a .part file, so one left behind is ignored
    assert [path.name for path in engine.out_dir.glob("*.part")] in ([], ["subtitles.srt.part"])


def test_a_failed_short_lines_run_leaves_the_same_long_captions_as_a_good_one(engine, monkeypatch):
    with_words(monkeypatch)
    assert engine.run() == 0
    good = (engine.out_dir / "captions.srt").read_bytes()
    for leftover in list(engine.out_dir.glob("*")):
        leftover.unlink()
    monkeypatch.setenv("FAKE_ENGINE_WORDS_FAIL", "1")
    assert engine.run() == 0
    assert (engine.out_dir / "captions.srt").read_bytes() == good


@pytest.mark.parametrize("name", ["captions.srt", "subtitles.srt", "captions.srt.part", "subtitles.srt.part"])
def test_a_direct_run_is_refused_when_an_output_name_is_already_in_the_folder(engine, capsys, name):
    engine.out_dir.mkdir(exist_ok=True)
    (engine.out_dir / name).write_bytes(b"older run")
    assert engine.run() == 2
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err.startswith("usage:") and captured.err.count("\n") == 1
    assert engine.events() == []  # nothing of the engine was imported, no model loaded, no audio decoded
    assert [path.name for path in engine.out_dir.iterdir()] == [name]
    assert (engine.out_dir / name).read_bytes() == b"older run"


def test_a_direct_run_is_not_refused_for_other_files_such_as_the_tools_engine_err(engine, monkeypatch):
    with_words(monkeypatch)
    engine.out_dir.mkdir(exist_ok=True)
    (engine.out_dir / "engine.err").write_bytes(b"the tool's own file")
    assert engine.run() == 0
    assert (engine.out_dir / "engine.err").read_bytes() == b"the tool's own file"
    assert (engine.out_dir / "captions.srt").is_file() and (engine.out_dir / "subtitles.srt").is_file()


@pytest.mark.parametrize("name", ["captions.srt", "subtitles.srt", "captions.srt.part", "subtitles.srt.part"])
def test_a_real_process_is_refused_with_exit_2_when_an_output_name_is_already_there(tmp_path, name):
    (tmp_path / name).write_bytes(b"older run")
    result = run_helper("talk.mp3", str(tmp_path), "Claude Code.")
    assert result.returncode == 2 and result.stderr.startswith("usage:") and result.stderr.count("\n") == 1
    assert [path.name for path in tmp_path.iterdir()] == [name]


class BrokenStderr:
    """A standard error that cannot be written (the tool's ``engine.err`` on a full disk)."""

    def write(self, text):
        raise OSError("no space left on device")

    def flush(self):
        raise OSError("no space left on device")


def test_a_failing_diagnostic_write_never_turns_a_subtitle_failure_into_a_failed_run(engine, monkeypatch, capsys):
    with_words(monkeypatch)

    def broken(captions, language, audio_end):
        raise RuntimeError("the builder broke")

    monkeypatch.setattr(engine_helper, "short_lines", broken)
    monkeypatch.setattr(sys, "stderr", BrokenStderr())  # the subtitle failure and its diagnostic fail together
    assert engine.run() == 0
    only_the_long_captions(engine, capsys)
    assert not list(engine.out_dir.glob("*.part"))


def test_a_failing_diagnostic_write_never_turns_a_word_collection_failure_into_a_failed_run(engine, monkeypatch, capsys):
    with_words(monkeypatch)
    monkeypatch.setenv("FAKE_ENGINE_WORDS_FAIL", "2")
    monkeypatch.setattr(sys, "stderr", BrokenStderr())
    assert engine.run() == 0
    only_the_long_captions(engine, capsys)


def test_a_real_timing_rejection_by_the_final_check_keeps_the_long_captions(engine, monkeypatch, capsys):
    # two captions that overlap in time, with words that join to their texts: only the final check can refuse them
    overlapping = [
        [0.0, 3.0, "Hello there.", [[0.0, 1.0, " Hello"], [1.0, 3.0, " there."]]],
        [2.0, 5.0, "And more.", [[2.0, 3.0, " And"], [3.0, 5.0, " more."]]],
    ]
    with_words(monkeypatch, overlapping)
    assert engine.run() == 0
    only_the_long_captions(engine, capsys, overlapping)
    assert not list(engine.out_dir.glob("*.part"))
