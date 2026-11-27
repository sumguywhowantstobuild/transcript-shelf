"""The transcriber and its captions: the command, the environment, the transcribe step, and reading ``.srt`` text.

The captions are made from strangers' audio, so ``parse_srt`` is tested with lines that look like cue
numbers and times, with text that must survive whole, and with a fuzz run that measures the slowest input.
The transcribe step runs ``tests/fakes/fake_engine.py`` through the real watched runner.
"""

import json
import math
import os
import random
import sys
import time
from dataclasses import replace
from pathlib import Path

import pid_guard
import pytest

from study_transcriber import captions as captions_module
from study_transcriber import proc
from study_transcriber.captions import (
    Cue, DamagedCaptions, EngineUnusable, NoSpeech, engine_command, engine_env, parse_srt, progress_value, transcribe,
)
from study_transcriber.download import StepFailed
from study_transcriber.settings import Settings
from study_transcriber.startup import Tools, tools_from

FAKES = Path(__file__).parent / "fakes"
BASE_PYTHON = Path(sys.base_prefix) / "python.exe"  # no launcher between the test and the program
NO_SPEECH = "No speech was found in that audio."
DAMAGED = "The captions the transcriber wrote are damaged, so part of the text would be missing."
STALL = "No new text for 10 minutes, so the run was stopped."
UNSTOPPABLE = ("The stuck run could not be stopped. Close this window and open it again; "
               "if links still fail, restart the laptop.")
WATCH = {"tick": 0.05, "kill_wait": 5}  # a short tick and kill wait, so a stalled fake is stopped in under a second


@pytest.fixture
def tools(tmp_path):
    (tmp_path / "engine").mkdir()
    return Tools(ytdlp=["yt-dlp"], engine=[sys.executable, str(FAKES / "fake_engine.py")],
                 engine_dir=tmp_path / "engine", ffprobe=["ffprobe"])


@pytest.fixture
def settings(tmp_path):
    return Settings(transcripts=tmp_path / "transcripts", transcripts_remote="", engine=tmp_path / "engine",
                    ytdlp=tmp_path / "yt-dlp.exe", word_list="Claude Code, Claude.", home=tmp_path)


@pytest.fixture
def calls(tmp_path, monkeypatch):
    """The fake engine logs each call here; returns a function that reads them."""
    log = tmp_path / "engine.log"
    monkeypatch.setenv("FAKE_ENGINE_RECORD", str(log))
    return lambda: [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "youtube-abc123.mp3"
    path.write_bytes(b"audio")
    return path


def failure(call, *args) -> tuple[str, str]:
    with pytest.raises(StepFailed) as raised:
        call(*args)
    return raised.value.step, raised.value.message


# The command and the environment


def test_engine_command_holds_isolated_flag_and_paths(tmp_path):
    settings = Settings(transcripts=tmp_path, transcripts_remote="",
                        engine=tmp_path / "eng", ytdlp=tmp_path, word_list="Claude Code, Claude.", home=tmp_path)
    real_tools = tools_from(settings)
    cmd = engine_command(real_tools, tmp_path / "a b.mp3", tmp_path / "out dir", "Claude Code, Claude.")
    assert cmd[0] == str(tmp_path / "eng" / "python" / "python.exe")  # the engine's own Python, not the tool's
    assert cmd[1] == "-I"  # isolated: no PYTHON* variables, no user packages, no current folder
    assert Path(cmd[2]).name == "engine_helper.py" and Path(cmd[2]).is_file()
    assert cmd[3:] == [str(tmp_path / "a b.mp3"), str(tmp_path / "out dir"), "Claude Code, Claude."]
    assert real_tools.engine_dir == tmp_path / "eng"


def test_engine_command_is_the_prefix_then_the_three_arguments(tools, tmp_path):
    cmd = engine_command(tools, tmp_path / "a.mp3", tmp_path, "")
    assert cmd[:len(tools.engine)] == tools.engine and cmd[len(tools.engine):] == [
        str(tmp_path / "a.mp3"), str(tmp_path), ""]


def test_engine_env_sets_offline_and_telemetry_and_libs_first():
    base = {"PATH": r"C:\a;C:\b", "KEEP": "me"}
    env = engine_env(base, Path(r"C:\eng"), "gpu")
    assert env == {"PATH": r"C:\eng\libs;C:\a;C:\b", "KEEP": "me", "HF_HUB_OFFLINE": "1", "ORT_DISABLE_TELEMETRY": "1",
                   "STUDY_TRANSCRIBER_DEVICE": "gpu"}
    assert env["PATH"].split(os.pathsep)[0] == str(Path(r"C:\eng") / "libs")
    assert base == {"PATH": r"C:\a;C:\b", "KEEP": "me"}  # the mapping it was given is not changed
    assert "BUZZ_DISABLE_TELEMETRY" not in env


def test_engine_env_keeps_one_path_whatever_its_spelling_and_overrides_set_values():
    env = engine_env({"Path": r"C:\a", "HF_HUB_OFFLINE": "0", "ORT_DISABLE_TELEMETRY": "0"}, Path(r"C:\eng"), "gpu")
    assert [key for key in env if key.upper() == "PATH"] == ["Path"]
    assert env["Path"] == r"C:\eng\libs;C:\a" and env["HF_HUB_OFFLINE"] == "1" and env["ORT_DISABLE_TELEMETRY"] == "1"
    assert engine_env({}, Path(r"C:\eng"), "gpu") == {
        "PATH": r"C:\eng\libs", "HF_HUB_OFFLINE": "1", "ORT_DISABLE_TELEMETRY": "1", "STUDY_TRANSCRIBER_DEVICE": "gpu"}


def test_engine_env_does_not_touch_os_environ(monkeypatch):
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv("STUDY_TRANSCRIBER_DEVICE", raising=False)
    before = dict(os.environ)
    env = engine_env(os.environ, Path(r"C:\eng"), "cpu")
    assert env["HF_HUB_OFFLINE"] == "1" and env["STUDY_TRANSCRIBER_DEVICE"] == "cpu"
    assert dict(os.environ) == before and "HF_HUB_OFFLINE" not in os.environ


@pytest.mark.parametrize("device", ["gpu", "cpu"])
def test_engine_env_names_the_device_whatever_was_in_the_environment_before(device):
    env = engine_env({"STUDY_TRANSCRIBER_DEVICE": "something else", "PATH": r"C:\a"}, Path(r"C:\eng"), device)
    assert env["STUDY_TRANSCRIBER_DEVICE"] == device  # the tool's word, never an inherited one


# Reading captions


@pytest.mark.parametrize("srt", [
    "", "garbage", "1\n00:00:05,000 --> 00:00:01,000\nhi\n", "1\n00:00:00,000 --> 00:00:01,000\n\n",
])
def test_bad_captions_are_no_speech(srt):
    with pytest.raises(NoSpeech):
        parse_srt(srt)


def test_no_speech_is_a_transcribe_failure_with_a_plain_message():
    with pytest.raises(NoSpeech) as raised:
        parse_srt("")
    assert (raised.value.step, raised.value.message) == ("transcribe", NO_SPEECH)


def test_bom_and_crlf_parsed():
    assert parse_srt("﻿1\r\n00:00:01,000 --> 00:00:02,500\r\nhi\r\n")[0] == Cue(1.0, 2.5, "hi")


def test_multiline_cue_joined():
    assert parse_srt("1\n00:00:01,000 --> 00:00:02,000\na\nb\n") == [Cue(1.0, 2.0, "a b")]


def test_times_use_hours_minutes_seconds_and_milliseconds():
    assert parse_srt("1\n01:02:03,004 --> 99:59:59,999\nx\n") == [Cue(3723.004, 359999.999, "x")]


def test_several_cues_and_a_cue_without_a_number():
    srt = ("1\n00:00:00,000 --> 00:00:01,000\none\n\n\n\n"
           "00:00:01,000 --> 00:00:02,000\ntwo\n\n"
           "7\n00:00:02,000 --> 00:00:02,000\nthree")
    assert parse_srt(srt) == [Cue(0.0, 1.0, "one"), Cue(1.0, 2.0, "two"), Cue(2.0, 2.0, "three")]


GOOD = "1\n00:00:00,000 --> 00:00:01,000\none\n\n"


@pytest.mark.parametrize("damaged", [
    "2\n00:00:09,000 --> 00:00:03,000\nreversed\n",
    "stray words\n",
    "3\n00:61:00,000 --> 00:62:00,000\nbad minutes\n",
    "4\nno time line\nat all\n",
    "5\n",
    "6\n7\n00:00:02,000 --> 00:00:03,000\ntwo numbers\n",
])
def test_words_never_vanish_a_damaged_block_among_good_ones_fails(damaged):
    for srt in (GOOD + damaged, damaged + "\n" + GOOD, GOOD + damaged + "\n" + GOOD):
        with pytest.raises(DamagedCaptions) as raised:
            parse_srt(srt)
        assert (raised.value.step, raised.value.message) == ("transcribe", DAMAGED)
        assert not isinstance(raised.value, NoSpeech)


def test_a_block_with_a_time_line_and_no_text_is_skipped_among_good_ones():
    srt = (GOOD + "2\n00:00:02,000 --> 00:00:03,000\n\n3\n00:00:09,000 --> 00:00:04,000\n\n"
           "00:00:03,000 --> 00:00:04,000\n\n4\n00:00:04,000 --> 00:00:05,000\nfour\n")
    assert parse_srt(srt) == [Cue(0.0, 1.0, "one"), Cue(4.0, 5.0, "four")]


def test_a_file_of_only_blocks_without_text_is_no_speech():
    with pytest.raises(NoSpeech):
        parse_srt("1\n00:00:00,000 --> 00:00:01,000\n\n\n2\n00:00:01,000 --> 00:00:02,000\n\n")


def test_a_file_without_any_valid_cue_is_no_speech_even_when_it_has_words():
    with pytest.raises(NoSpeech):
        parse_srt("stray words\n\n2\n00:00:09,000 --> 00:00:03,000\nreversed\n")


def test_a_healthy_file_with_trailing_blank_lines_and_no_final_newline_parses():
    two = GOOD + "2\n00:00:01,000 --> 00:00:02,000\ntwo"
    assert [c.text for c in parse_srt(two)] == ["one", "two"]
    assert [c.text for c in parse_srt(two + "\n\n\n  \n\n")] == ["one", "two"]
    assert [c.text for c in parse_srt("\n\n" + two + "\r\n\r\n")] == ["one", "two"]


def test_transcribe_fails_on_damaged_captions_and_names_the_kept_audio(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "text")
    monkeypatch.setenv("FAKE_ENGINE_SRT", GOOD + "stray words\n\n2\n00:00:02,000 --> 00:00:03,000\ntwo\n")
    with pytest.raises(DamagedCaptions) as raised:
        transcribe(tools, settings, audio, tmp_path / "b")
    assert (raised.value.step, raised.value.message) == ("transcribe", f"{DAMAGED} The audio is kept at: {audio}")


def test_text_that_looks_like_a_number_or_a_time_stays_text():
    srt = ("1\n00:00:01,000 --> 00:00:02,000\n42\n00:00:05,000 --> 00:00:06,000\n3\n-->\n\n"
           "2\n00:00:02,000 --> 00:00:03,000\nafter\n")
    assert parse_srt(srt) == [Cue(1.0, 2.0, "42 00:00:05,000 --> 00:00:06,000 3 -->"), Cue(2.0, 3.0, "after")]


def test_text_with_odd_separators_is_not_split():
    # str.splitlines would end the line at each of these; only \n, \r\n and \r end a line here.
    text = "a b\x0bc\x0cd\x85e\x1cf"
    assert parse_srt(f"1\n00:00:00,000 --> 00:00:01,000\n{text}\n") == [Cue(0.0, 1.0, text)]


def test_a_lone_carriage_return_ends_a_line():
    assert parse_srt("1\r00:00:00,000 --> 00:00:01,000\rhi\r") == [Cue(0.0, 1.0, "hi")]


def test_lines_are_trimmed_and_a_blank_line_with_spaces_ends_a_cue():
    srt = "1\n00:00:00,000 --> 00:00:01,000\n  hello  \n   \n2\n00:00:01,000 --> 00:00:02,000\nworld\n"
    assert parse_srt(srt) == [Cue(0.0, 1.0, "hello"), Cue(1.0, 2.0, "world")]


def test_non_ascii_digits_are_not_numbers_or_times():
    arabic = "١٢"  # digits that int() would accept
    with pytest.raises(NoSpeech):
        parse_srt(f"{arabic}\n00:00:00,000 --> 00:00:01,000\nhi\n")
    with pytest.raises(NoSpeech):
        parse_srt(f"1\n{arabic}:00:00,000 --> 00:00:01,000\nhi\n")


# The slowest and the strangest inputs

HOSTILE_LINES = ["7", "0", "00:00:01,000 --> 00:00:02,000", "-->", "1 --> 2", "00:00:09,999 --> 00:00:00,000",
                 "﻿bom", "a b", "a\x85b", "é中\U0001f600", "<i>x</i>", "9" * 40, ":::", "-" * 80]
WORDS = ["alpha", "beta", "gamma", "delta", "Claude", "n8n", "the", "a", "of", "tool."]


def random_cue_lines(rng: random.Random) -> list[str]:
    lines = []
    for _ in range(rng.choice([1, 1, 1, 2, 3, 5])):
        if rng.random() < 0.25:
            lines.append(rng.choice(HOSTILE_LINES))
        else:
            lines.append(" ".join(rng.choice(WORDS) for _ in range(rng.randint(1, 12))))
    return lines


def stamp(ms: int) -> str:
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def random_file(rng: random.Random, cues: int) -> tuple[str, list[Cue]]:
    """An .srt of valid cues whose text lines include numbers and times, and the cues it must give."""
    out, expected, clock = [], [], 0
    newline = rng.choice(["\n", "\r\n"])
    for number in range(1, cues + 1):
        start, end = clock, clock + rng.randint(0, 29999)
        lines = random_cue_lines(rng)
        out.append(newline.join([str(number), f"{stamp(start)} --> {stamp(end)}", *lines]) + newline)
        expected.append(Cue(start / 1000, end / 1000, " ".join(line.strip() for line in lines)))
        clock = end + rng.randint(0, 3000)
    blank = newline * rng.randint(1, 3)
    return ("﻿" if rng.random() < 0.3 else "") + blank.join(out), expected


def test_fuzz_valid_files_keep_every_cue_and_stay_fast():
    rng = random.Random(7)
    slowest = 0.0
    for size in [1, 2, 10, 50, 300, 1500, 4000] * 6:
        text, expected = random_file(rng, size)
        began = time.perf_counter()
        cues = parse_srt(text)
        slowest = max(slowest, time.perf_counter() - began)
        assert cues == expected
    print(f"slowest valid parse: {slowest:.4f} s")
    assert slowest < 1.0


def test_fuzz_hostile_text_raises_only_no_speech_and_stays_fast():
    rng = random.Random(11)
    pieces = ["1", "00:00:01,000 --> 00:00:02,000", "-->", "", " ", "\n", "\r\n", "﻿", "x", ":", "9" * 30,
              "00:00:09,000 --> 00:00:01,000", "a b", "\x00", "," * 20, "00:00:00,000 --> "]
    slowest = 0.0
    for _ in range(300):
        text = rng.choice(["\n", "\r\n", "\n\n", " "]).join(rng.choice(pieces) for _ in range(rng.randint(0, 400)))
        began = time.perf_counter()
        try:
            result = parse_srt(text)
            assert result and all(c.end >= c.start and c.text for c in result)
        except (NoSpeech, DamagedCaptions):
            pass
        slowest = max(slowest, time.perf_counter() - began)
    print(f"slowest hostile parse: {slowest:.4f} s")
    assert slowest < 1.0


@pytest.mark.parametrize("make", [
    lambda: "1" * 2_000_000,
    lambda: "1\n" + "0" * 2_000_000 + "\n",
    lambda: "\n" * 2_000_000,
    lambda: "\r" * 1_000_000,
    lambda: "1\n00:00:00,000 --> 00:00:01,000\n" + "word " * 400_000,
    lambda: "1\n00:00:00,000 --> 00:00:01,000\n" + "9" * 2_000_000,
    lambda: "00:00:00,000 --> 00:00:01,000\n" * 100_000,
    lambda: ("1\n00:00:00,000 --> 00:00:01,000\nx\n\n" * 60_000),
    lambda: ("-->" + " " * 50) * 50_000,
    lambda: "0:" * 1_000_000,
    lambda: "00:00:00,000 -->" + " " * 2_000_000 + "00:00:01,000\nhi",
    lambda: "﻿" * 1_000_000,
], ids=["digits", "number-line", "blank-lines", "carriage-returns", "long-text", "long-digit-text",
        "timestamps-only", "many-cues", "arrows", "colons", "padded-arrow", "bom-run"])
def test_pathological_shapes_are_quick_and_raise_only_no_speech(make):
    text = make()
    began = time.perf_counter()
    try:
        parse_srt(text)
    except (NoSpeech, DamagedCaptions):
        pass
    assert time.perf_counter() - began < 2.0


# The transcribe step


def kept(audio) -> str:
    return f"The audio is kept at: {audio}"


def test_transcribe_runs_the_helper_and_reads_its_captions_file(tools, settings, audio, tmp_path, calls, monkeypatch):
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    out_dir = tmp_path / "run" / "engine-1"
    cues = transcribe(tools, settings, audio, out_dir)
    assert cues == [Cue(0.0, 4.0, "Hello and welcome."), Cue(4.0, 9.5, "Today we use Claude Code to build a small tool.")]
    [call] = calls()
    assert call["argv"] == engine_command(tools, audio, out_dir, "Claude Code, Claude.")[len(tools.engine):]
    assert Path(call["cwd"]) == tools.engine_dir  # the helper's working folder is the engine folder
    assert call["HF_HUB_OFFLINE"] == "1" and call["ORT_DISABLE_TELEMETRY"] == "1"  # the helper sees them ...
    assert call["BUZZ_DISABLE_TELEMETRY"] is None
    assert call["path_first"] == str(tools.engine_dir / "libs")  # ... and the engine's libraries come first
    assert "HF_HUB_OFFLINE" not in os.environ  # ... and this process does not


def test_transcribe_keeps_the_helpers_error_text_in_the_run_folder_only(tools, settings, audio, tmp_path):
    out_dir = tmp_path / "run" / "engine-1"
    transcribe(tools, settings, audio, out_dir)
    assert (out_dir / "engine.err").is_file()


def test_transcribe_accepts_an_existing_empty_folder(tools, settings, audio, tmp_path):
    out_dir = tmp_path / "engine-1"
    out_dir.mkdir()
    assert len(transcribe(tools, settings, audio, out_dir)) == 2


def test_progress_reaches_the_caller_in_order(tools, settings, audio, tmp_path):
    heard: list[tuple[float, float]] = []
    transcribe(tools, settings, audio, tmp_path / "b", on_progress=lambda at, of: heard.append((at, of)))
    assert heard == [(4.0, 9.5), (9.5, 9.5)]


@pytest.mark.parametrize("value, expected", [
    ('{"at": 1, "of": 5}', (1.0, 5.0)), ('{"at": 0, "of": 0}', (0.0, 0.0)), ('{"of": 5.5, "at": 2.25}', (2.25, 5.5)),
    (' {"at": 1.5, "of": 3} ', (1.5, 3.0)), ('{"at": 1e2, "of": 1E3}', (100.0, 1000.0)),
    ('{"at": 1, "at": 2, "of": 3}', (2.0, 3.0)),
])
def test_progress_value_reads_the_one_shape(value, expected):
    assert progress_value(value) == expected


@pytest.mark.parametrize("line", [
    "", "   ", "not json", "rubbish 12 ####", "7", "[1, 2]", '"at"', "null", "true", '{"at": 1}', '{"of": 1}',
    '{"at": 1, "of": 2, "extra": 3}', '{"at": 1, "of": 2, "ok": true}', '{"at": "1", "of": 2}', '{"at": 1, "of": "2"}',
    '{"at": true, "of": 2}', '{"at": 1, "of": false}', '{"at": null, "of": 2}', '{"at": [1], "of": 2}',
    '{"at": {"x": 1}, "of": 2}', '{"at": NaN, "of": 2}', '{"at": 1, "of": NaN}', '{"at": Infinity, "of": 2}',
    '{"at": 1, "of": -Infinity}', '{"at": 1e999, "of": 2}', '{"at": -1, "of": 2}', '{"at": 1, "of": -0.5}',
    '{"At": 1, "of": 2}', '{"at ": 1, "of": 2}', '{"at": 1, "of": 2} x', '{"at": 1, "of": 2}{"at": 3, "of": 4}',
    "{'at': 1, 'of': 2}", '{"at": 1,, "of": 2}', "[" * 150, '{"at": 1, "of": ' + "9" * 400 + "}",
    '{"at": 1, "of": 2' + " " * 200 + "}", "\x00", '{"at": 1, "of": 2}\x00',
])
def test_progress_value_refuses_every_other_shape(line):
    assert progress_value(line) is None


def test_progress_value_refuses_a_line_over_200_characters_even_when_it_is_the_shape():
    def padded(length: int) -> str:
        return '{"at": 1,' + " " * (length - len('{"at": 1,"of": 2}')) + '"of": 2}'

    assert len(padded(200)) == 200 and progress_value(padded(200)) == (1.0, 2.0)
    assert len(padded(201)) == 201 and progress_value(padded(201)) is None


def test_fuzz_progress_value_passes_only_the_shape_and_none_is_slow():
    rng = random.Random(3)
    junk_pieces = ['{"at": ', '"of": ', "1", "2.5", "-3", "NaN", "Infinity", "null", "true", '"x"', ",", "{", "}", "[", "]",
                   "9" * 30, "1e999", " ", "\x00", "é", ":", '"at"', '"of"', "1" * 190]
    slowest = 0.0
    for _ in range(3000):
        if rng.random() < 0.5:
            at, of = rng.choice([0, 1, 2.5, 7, 1e6, 3600.123]), rng.choice([0, 1, 14.0, 3600, 15000.5])
            line = json.dumps({"at": at, "of": of})
            expected = (float(at), float(of))
        else:
            line = "".join(rng.choice(junk_pieces) for _ in range(rng.randint(0, 12)))
            expected = None
        began = time.perf_counter()
        result = progress_value(line)
        slowest = max(slowest, time.perf_counter() - began)
        if expected is not None:
            assert result == expected, line
        elif result is not None:  # junk that happened to be the shape: it must then really be the shape
            at, of = result
            assert math.isfinite(at) and math.isfinite(of) and at >= 0 and of >= 0 and len(line) <= 200
    print(f"slowest progress line: {slowest:.5f} s")
    assert slowest < 0.05


def scripted(monkeypatch, script=None, result=None, error=None):
    """Replace the watched runner in ``captions`` with one that runs ``script(on_line)`` and answers ``result``
    (or raises ``error``); returns what it was called with."""
    called: dict = {}

    def fake(cmd, env, cwd, stderr_path, on_line, stall_seconds, **kwargs):
        called.update(cmd=cmd, env=env, cwd=cwd, stderr_path=stderr_path, stall_seconds=stall_seconds, kwargs=kwargs)
        if script:
            script(on_line)
        if error:
            raise error
        return result or proc.WatchedResult(0, False, False)

    monkeypatch.setattr(captions_module, "run_watched", fake)
    return called


def test_only_increasing_finite_at_counts(tools, settings, audio, tmp_path, monkeypatch):
    answers: list[bool] = []
    heard: list[tuple[float, float]] = []

    def script(on_line):
        for line in ['{"at": 0, "of": 10}', '{"at": 0, "of": 10}', '{"at": 3.5, "of": 10}', '{"at": 3.5, "of": 10}',
                     '{"at": 2, "of": 10}', '{"at": NaN, "of": 10}', '{"at": Infinity, "of": 10}',
                     '{"at": "9", "of": 10}', "rubbish", "", '{"at": 3.6, "of": 10}', '{"at": -1, "of": 10}',
                     '{"at": 3.6, "of": 12}', '{"at": 4, "of": 1e999}', '{"at": 4, "of": 10, "x": 1}',
                     '{"at": 9, "of": 10}']:
            answers.append(on_line(line))
        (tmp_path / "b" / "captions.srt").write_text(GOOD, encoding="utf-8")

    scripted(monkeypatch, script)
    transcribe(tools, settings, audio, tmp_path / "b", on_progress=lambda at, of: heard.append((at, of)))
    assert answers == [True, False, True, False, False, False, False, False, False, False, True, False, False,
                       False, False, True]
    assert heard == [(0.0, 10.0), (3.5, 10.0), (3.6, 10.0), (9.0, 10.0)]


def test_a_progress_that_does_not_count_does_not_reach_the_caller_even_when_it_is_the_shape(tools, settings, audio, tmp_path,
                                                                                         monkeypatch):
    heard: list = []
    scripted(monkeypatch, lambda on_line: [on_line('{"at": 5, "of": 9}'), on_line('{"at": 5, "of": 9}'),
                                           (tmp_path / "b" / "captions.srt").write_text(GOOD, encoding="utf-8")])
    transcribe(tools, settings, audio, tmp_path / "b", on_progress=lambda at, of: heard.append(at))
    assert heard == [5.0]


def test_a_run_of_progress_lines_repeating_the_same_at_is_stopped(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "repeat")
    heard: list = []
    started = time.monotonic()
    assert failure(lambda: transcribe(tools, settings, audio, tmp_path / "b", on_progress=lambda at, of: heard.append(at),
                                      stall_seconds=3.0, **WATCH)) == (
        "transcribe", f"No new text for 0 minutes, so the run was stopped. {kept(audio)}")
    assert heard == [5.0] and time.monotonic() - started < 15


def test_stall_fails_with_audio_kept(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "stall")
    out_dir = tmp_path / "b"
    heard: list = []
    started = time.monotonic()
    assert failure(lambda: transcribe(tools, settings, audio, out_dir, on_progress=lambda at, of: heard.append(at),
                                      stall_seconds=3.0, **WATCH)) == (
        "transcribe", f"No new text for 0 minutes, so the run was stopped. {kept(audio)}")
    assert time.monotonic() - started < 15 and heard == [1.0]
    assert audio.is_file()  # the audio is left where it was
    assert (out_dir / "engine.err").is_file()


@pytest.mark.parametrize("mode", ["silent", "rubbish"])
def test_a_helper_that_prints_nothing_or_only_rubbish_is_stopped_at_the_limit(tools, settings, audio, tmp_path, monkeypatch,
                                                                                mode):
    monkeypatch.setenv("FAKE_ENGINE_MODE", mode)
    heard: list = []
    started = time.monotonic()
    assert failure(lambda: transcribe(tools, settings, audio, tmp_path / "b", on_progress=lambda at, of: heard.append(at),
                                      stall_seconds=3.0, **WATCH)) == (
        "transcribe", f"No new text for 0 minutes, so the run was stopped. {kept(audio)}")
    assert heard == [] and time.monotonic() - started < 15


def test_the_stall_message_gives_the_minutes_of_the_limit(tools, settings, audio, tmp_path, monkeypatch):
    for seconds, words in [(600, "10 minutes"), (60, "1 minute"), (900, "15 minutes"), (0.5, "0 minutes")]:
        scripted(monkeypatch, result=proc.WatchedResult(1, True, False))
        assert failure(transcribe, tools, settings, audio, tmp_path / f"b{seconds}", lambda at, of: None, seconds) == (
            "transcribe", f"No new text for {words}, so the run was stopped. {kept(audio)}")
    scripted(monkeypatch, result=proc.WatchedResult(1, True, False))
    assert failure(transcribe, tools, settings, audio, tmp_path / "default") == ("transcribe", f"{STALL} {kept(audio)}")


def test_the_default_limit_is_ten_minutes():
    assert captions_module.ENGINE_STALL_SECONDS == 600


def test_unstoppable_message(tools, settings, audio, tmp_path, monkeypatch):
    # A program that exits at once but leaves a child holding its output: nothing for a tree kill to follow.
    pid_file = tmp_path / "pid"
    monkeypatch.setenv("FAKE_ENGINE_MODE", "orphan")
    monkeypatch.setenv("FAKE_ENGINE_PIDFILE", str(pid_file))
    started = time.monotonic()
    try:
        # 3 s, not less: the limit runs from the start, and the fake engine's Python (seconds on a cold start under load)
        # must have started its child before it is reached, or the plain stall message comes instead.
        assert failure(lambda: transcribe(replace_engine(tools, [str(BASE_PYTHON), str(FAKES / "fake_engine.py")]),
                                          settings, audio, tmp_path / "b", stall_seconds=3, tick=0.05,
                                          kill_wait=0.5)) == ("transcribe", f"{UNSTOPPABLE} {kept(audio)}")
    finally:
        # Nothing when the engine was stopped before it wrote the file (the assert above says why); never a process that
        # was given the child's number after the child ended.
        pid_guard.stop_listed(pid_file)
    assert pid_file.is_file(), "the engine never started its child, so the message is not about one"
    assert time.monotonic() - started < 15  # the 3 s limit, the kill wait and room for load, not the child's minute


def replace_engine(tools, engine):
    return Tools(ytdlp=tools.ytdlp, engine=engine, engine_dir=tools.engine_dir, ffprobe=tools.ffprobe)


@pytest.mark.parametrize("code, message", [
    (30, "The speech engine could not be used on the graphics card."), (31, "That audio could not be read."),
    (7, "The transcriber did not finish (exit code 7)."), (1, "The transcriber did not finish (exit code 1)."),
    (2, "The transcriber did not finish (exit code 2)."), (3221225477, "The transcriber did not finish (exit code 3221225477)."),
])
def test_exit_codes_each_give_their_own_message_with_the_audio_kept(tools, settings, audio, tmp_path, monkeypatch, code, message):
    scripted(monkeypatch, result=proc.WatchedResult(code, False, False))
    assert failure(transcribe, tools, settings, audio, tmp_path / "b") == ("transcribe", f"{message} {kept(audio)}")


def test_exit_30_graphics_card_message(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit30")
    assert failure(transcribe, tools, settings, audio, tmp_path / "b") == (
        "transcribe", f"The speech engine could not be used on the graphics card. {kept(audio)}")


def test_exit_30_on_the_processor_names_the_processor(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit30")
    on_cpu = replace(settings, engine_device="cpu")
    assert failure(transcribe, tools, on_cpu, audio, tmp_path / "b") == (
        "transcribe", f"The speech engine could not be used on the processor. {kept(audio)}")


@pytest.mark.parametrize("device", ["gpu", "cpu"])
def test_exit_30_is_marked_on_the_failure_and_no_other_failure_is(tools, settings, audio, tmp_path, monkeypatch, device):
    """The window tells an engine failure from any other by this field, never by reading the message."""
    on_device = replace(settings, engine_device=device)
    for mode, marked in (("exit30", True), ("exit31", False), ("exit7", False), ("nocaptions", False)):
        monkeypatch.setenv("FAKE_ENGINE_MODE", mode)
        with pytest.raises(StepFailed) as raised:
            transcribe(tools, on_device, audio, tmp_path / f"{device}-{mode}")
        assert isinstance(raised.value, EngineUnusable) is marked, mode
    scripted(monkeypatch, result=proc.WatchedResult(None, True, False))
    with pytest.raises(StepFailed) as stalled:
        transcribe(tools, on_device, audio, tmp_path / f"{device}-stall")
    assert not isinstance(stalled.value, EngineUnusable)


def test_the_helper_is_told_the_device_the_settings_name_on_every_run(tools, settings, audio, tmp_path, calls, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "ok")
    transcribe(tools, settings, audio, tmp_path / "gpu-run")
    transcribe(tools, replace(settings, engine_device="cpu"), audio, tmp_path / "cpu-run")
    assert [row["STUDY_TRANSCRIBER_DEVICE"] for row in calls()] == ["gpu", "cpu"]


def test_exit_31_audio_message(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit31")
    assert failure(transcribe, tools, settings, audio, tmp_path / "b") == (
        "transcribe", f"That audio could not be read. {kept(audio)}")


def test_other_exit_message(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "exit7")
    assert failure(transcribe, tools, settings, audio, tmp_path / "b") == (
        "transcribe", f"The transcriber did not finish (exit code 7). {kept(audio)}")


def test_a_non_zero_exit_wins_over_captions_it_left_behind(tools, settings, audio, tmp_path, monkeypatch):
    def script(on_line):
        (tmp_path / "b" / "captions.srt").write_text(GOOD, encoding="utf-8")

    scripted(monkeypatch, script, proc.WatchedResult(7, False, False))
    assert failure(transcribe, tools, settings, audio, tmp_path / "b")[1].startswith("The transcriber did not finish (exit code 7).")


@pytest.mark.parametrize("result, expected", [
    (proc.WatchedResult(None, True, True), UNSTOPPABLE),
    (proc.WatchedResult(0, True, True), UNSTOPPABLE),
    (proc.WatchedResult(30, True, False), STALL),
    (proc.WatchedResult(None, False, True), UNSTOPPABLE),
    (proc.WatchedResult(31, False, False), "That audio could not be read."),
])
def test_the_checks_after_a_run_go_in_order_unstoppable_stalled_exit_code_then_the_file(
        tools, settings, audio, tmp_path, monkeypatch, result, expected):
    scripted(monkeypatch, result=result)
    assert failure(transcribe, tools, settings, audio, tmp_path / "b") == ("transcribe", f"{expected} {kept(audio)}")


def test_no_speech_still_no_speech(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "silence")
    with pytest.raises(NoSpeech) as raised:
        transcribe(tools, settings, audio, tmp_path / "b")
    assert raised.value.step == "transcribe"
    assert raised.value.message == f"{NO_SPEECH} {kept(audio)}"


def test_exit_0_without_a_captions_file_is_a_failure(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "nocaptions")
    assert failure(transcribe, tools, settings, audio, tmp_path / "b") == (
        "transcribe", f"The transcriber finished without readable captions. {kept(audio)}")


def test_captions_that_are_not_utf8_fail_clearly(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "badbytes")
    assert failure(transcribe, tools, settings, audio, tmp_path / "b") == (
        "transcribe", f"The transcriber finished without readable captions. {kept(audio)}")


def test_a_caption_file_that_is_a_folder_is_not_readable(tools, settings, audio, tmp_path, monkeypatch):
    scripted(monkeypatch, lambda on_line: (tmp_path / "b" / "captions.srt").mkdir())
    assert failure(transcribe, tools, settings, audio, tmp_path / "b") == (
        "transcribe", f"The transcriber finished without readable captions. {kept(audio)}")


def test_only_captions_srt_is_read_whatever_else_is_in_the_folder(tools, settings, audio, tmp_path, monkeypatch):
    def script(on_line):
        folder = tmp_path / "b"
        (folder / "captions.srt").write_text(GOOD, encoding="utf-8")
        (folder / "captions.srt.part").write_text("1\n00:00:00,000 --> 00:00:01,000\npart\n", encoding="utf-8")
        (folder / "other (transcribed).srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nstray\n", encoding="utf-8")

    scripted(monkeypatch, script)
    assert transcribe(tools, settings, audio, tmp_path / "b") == [Cue(0.0, 1.0, "one")]


def test_captions_with_a_bom_and_crlf_are_read(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_ENGINE_MODE", "text")
    monkeypatch.setenv("FAKE_ENGINE_SRT", "﻿1\r\n00:00:01,000 --> 00:00:02,500\r\nhéllo\r\n")
    assert transcribe(tools, settings, audio, tmp_path / "b") == [Cue(1.0, 2.5, "héllo")]


def test_out_dir_must_be_empty(tools, settings, audio, tmp_path, calls):
    out_dir = tmp_path / "engine-1"
    out_dir.mkdir()
    (out_dir / "captions.srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nold\n")
    step, message = failure(transcribe, tools, settings, audio, out_dir)
    assert step == "transcribe"
    assert message == f"The folder for the transcriber's captions is not empty. {kept(audio)}"
    assert not (tmp_path / "engine.log").exists()  # the helper never ran
    assert [path.name for path in out_dir.iterdir()] == ["captions.srt"]  # and the old file is as it was


def test_out_dir_with_a_folder_inside_is_not_empty(tools, settings, audio, tmp_path):
    out_dir = tmp_path / "engine-1"
    (out_dir / "sub").mkdir(parents=True)
    assert failure(transcribe, tools, settings, audio, out_dir) == (
        "transcribe", f"The folder for the transcriber's captions is not empty. {kept(audio)}")


def test_out_dir_that_cannot_be_made_is_a_failure(tools, settings, audio, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert failure(transcribe, tools, settings, audio, blocker / "engine-1") == (
        "transcribe", f"The folder for the transcriber's captions could not be used. {kept(audio)}")


def test_a_missing_engine_is_a_transcribe_failure(settings, audio, tmp_path):
    (tmp_path / "engine").mkdir()
    gone = Tools(ytdlp=[], engine=[str(tmp_path / "nope.exe")], engine_dir=tmp_path / "engine", ffprobe=[])
    assert failure(transcribe, gone, settings, audio, tmp_path / "b") == (
        "transcribe", f"The transcriber could not be started. {kept(audio)}")


def test_a_missing_engine_folder_is_a_start_failure_too(tools, settings, audio, tmp_path):
    gone = Tools(ytdlp=[], engine=tools.engine, engine_dir=tmp_path / "no-engine-folder", ffprobe=[])
    assert failure(transcribe, gone, settings, audio, tmp_path / "b") == (
        "transcribe", f"The transcriber could not be started. {kept(audio)}")


def test_transcribe_gives_the_runner_its_command_environment_folder_and_error_file(tools, settings, audio, tmp_path, monkeypatch):
    called = scripted(monkeypatch, lambda on_line: (tmp_path / "b" / "captions.srt").write_text(GOOD, encoding="utf-8"))
    transcribe(tools, settings, audio, tmp_path / "b")
    assert called["cmd"] == engine_command(tools, audio, tmp_path / "b", settings.word_list)
    assert called["env"] == engine_env(os.environ, tools.engine_dir, settings.engine_device)
    assert called["cwd"] == tools.engine_dir and called["stderr_path"] == tmp_path / "b" / "engine.err"
    assert called["stall_seconds"] == 600 and called["kwargs"] == {}


def test_transcribe_passes_the_watch_settings_on(tools, settings, audio, tmp_path, monkeypatch):
    called = scripted(monkeypatch, lambda on_line: (tmp_path / "b" / "captions.srt").write_text(GOOD, encoding="utf-8"))
    clock = lambda: 1.0  # noqa: E731
    transcribe(tools, settings, audio, tmp_path / "b", stall_seconds=9, clock=clock, tick=0.5, kill_wait=7)
    assert called["stall_seconds"] == 9
    assert called["kwargs"]["clock"] is clock and called["kwargs"]["tick"] == 0.5 and called["kwargs"]["kill_wait"] == 7
