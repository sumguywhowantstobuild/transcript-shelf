"""Buzz and its captions: the command, the environment, the transcribe step, and reading ``.srt`` text.

The captions are made from strangers' audio, so ``parse_srt`` is tested with lines that look like cue
numbers and times, with text that must survive whole, and with a fuzz run that measures the slowest input.
"""

import json
import os
import random
import sys
import time
from pathlib import Path

import pytest

from study_transcriber.captions import (
    Cue, DamagedCaptions, NoSpeech, buzz_command, buzz_env, parse_srt, transcribe,
)
from study_transcriber.download import StepFailed
from study_transcriber.settings import Settings
from study_transcriber.startup import Tools

FAKES = Path(__file__).parent / "fakes"
NO_SPEECH = "No speech was found in that audio."
DAMAGED = "The captions Buzz wrote are damaged, so part of the text would be missing."


@pytest.fixture
def tools():
    return Tools(ytdlp=["yt-dlp"], buzz=[sys.executable, str(FAKES / "fake_buzz.py")],
                 ffprobe=["ffprobe"], hub_python=["python"])


@pytest.fixture
def settings(tmp_path):
    return Settings(hub=tmp_path / "hub", hub_python=tmp_path / "hub" / "python.exe",
                    transcripts=tmp_path / "transcripts", transcripts_remote="", buzz=tmp_path / "Buzz.exe",
                    ytdlp=tmp_path / "yt-dlp.exe", model_size="small", word_list="Claude Code, Claude.",
                    home=tmp_path)


@pytest.fixture
def calls(tmp_path, monkeypatch):
    """The fake Buzz logs each call here; returns a function that reads them."""
    log = tmp_path / "buzz.log"
    monkeypatch.setenv("FAKE_BUZZ_LOG", str(log))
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


def test_buzz_command_exact(tools, tmp_path):
    cmd = buzz_command(tools, tmp_path / "a.mp3", tmp_path, "small", "Claude Code, Claude.")
    assert cmd[:len(tools.buzz)] == tools.buzz
    assert cmd[len(tools.buzz):] == ["add", "--task", "transcribe", "--model-type", "fasterwhisper", "--model-size",
        "small", "--srt", "--prompt", "Claude Code, Claude.", "-d", str(tmp_path), "--hide-gui", str(tmp_path / "a.mp3")]


def test_buzz_env_turns_telemetry_off():
    assert buzz_env({"PATH": "x"})["BUZZ_DISABLE_TELEMETRY"] == "true"


def test_buzz_env_keeps_the_rest_and_overrides_a_set_value():
    base = {"PATH": "x", "BUZZ_DISABLE_TELEMETRY": "false"}
    assert buzz_env(base) == {"PATH": "x", "BUZZ_DISABLE_TELEMETRY": "true"}
    assert base["BUZZ_DISABLE_TELEMETRY"] == "false"  # the mapping it was given is not changed


def test_buzz_env_does_not_touch_os_environ(monkeypatch):
    monkeypatch.delenv("BUZZ_DISABLE_TELEMETRY", raising=False)
    before = dict(os.environ)
    env = buzz_env(os.environ)
    assert env["BUZZ_DISABLE_TELEMETRY"] == "true"
    assert dict(os.environ) == before and "BUZZ_DISABLE_TELEMETRY" not in os.environ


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
    monkeypatch.setenv("FAKE_BUZZ_MODE", "text")
    monkeypatch.setenv("FAKE_BUZZ_SRT", GOOD + "stray words\n\n2\n00:00:02,000 --> 00:00:03,000\ntwo\n")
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


def test_transcribe_runs_buzz_and_reads_the_one_srt(tools, settings, audio, tmp_path, calls, monkeypatch):
    monkeypatch.delenv("BUZZ_DISABLE_TELEMETRY", raising=False)
    out_dir = tmp_path / "run" / "buzz-1"
    cues = transcribe(tools, settings, audio, out_dir)
    assert cues == [Cue(0.0, 4.0, "Hello and welcome."), Cue(4.0, 9.5, "Today we use Claude Code to build a small tool.")]
    [call] = calls()
    assert call["argv"] == buzz_command(tools, audio, out_dir, "small", "Claude Code, Claude.")[len(tools.buzz):]
    assert call["telemetry"] == "true"  # Buzz sees it ...
    assert "BUZZ_DISABLE_TELEMETRY" not in os.environ  # ... and this process does not


def test_transcribe_accepts_an_existing_empty_folder(tools, settings, audio, tmp_path):
    out_dir = tmp_path / "buzz-1"
    out_dir.mkdir()
    assert len(transcribe(tools, settings, audio, out_dir)) == 2


def test_buzz_nonzero_exit(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_BUZZ_MODE", "fail")
    assert failure(transcribe, tools, settings, audio, tmp_path / "b") == (
        "transcribe", f"Buzz did not finish (exit code 3). The audio is kept at: {audio}")


def test_no_srt_and_two_srt_fail(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_BUZZ_MODE", "none")
    step, message = failure(transcribe, tools, settings, audio, tmp_path / "none")
    assert step == "transcribe" and message == f"Buzz wrote 0 caption files, not 1. The audio is kept at: {audio}"
    monkeypatch.setenv("FAKE_BUZZ_MODE", "two")
    step, message = failure(transcribe, tools, settings, audio, tmp_path / "two")
    assert step == "transcribe" and message == f"Buzz wrote 2 caption files, not 1. The audio is kept at: {audio}"


def test_out_dir_must_be_empty(tools, settings, audio, tmp_path, calls):
    out_dir = tmp_path / "buzz-1"
    out_dir.mkdir()
    (out_dir / "old (transcribed on 01-Nov-2026 09-00-00).srt").write_text("1\n00:00:00,000 --> 00:00:01,000\nold\n")
    step, message = failure(transcribe, tools, settings, audio, out_dir)
    assert step == "transcribe" and message == f"The folder for Buzz's captions is not empty. The audio is kept at: {audio}"
    assert not (tmp_path / "buzz.log").exists()  # Buzz never ran
    assert len(list(out_dir.iterdir())) == 1  # and the old file is as it was


def test_out_dir_with_a_folder_inside_is_not_empty(tools, settings, audio, tmp_path):
    out_dir = tmp_path / "buzz-1"
    (out_dir / "sub").mkdir(parents=True)
    assert failure(transcribe, tools, settings, audio, out_dir)[0] == "transcribe"


def test_out_dir_that_cannot_be_made_is_a_failure(tools, settings, audio, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    step, message = failure(transcribe, tools, settings, audio, blocker / "buzz-1")
    assert step == "transcribe" and message == f"The folder for Buzz's captions could not be used. The audio is kept at: {audio}"


def test_empty_captions_are_no_speech_with_the_audio_kept(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_BUZZ_MODE", "empty")
    with pytest.raises(NoSpeech) as raised:
        transcribe(tools, settings, audio, tmp_path / "b")
    assert raised.value.step == "transcribe"
    assert raised.value.message == f"{NO_SPEECH} The audio is kept at: {audio}"


def test_captions_that_are_not_utf8_fail_clearly(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_BUZZ_MODE", "badbytes")
    assert failure(transcribe, tools, settings, audio, tmp_path / "b") == (
        "transcribe", f"Buzz wrote captions that could not be read. The audio is kept at: {audio}")


def test_captions_with_a_bom_and_crlf_from_buzz_are_read(tools, settings, audio, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_BUZZ_MODE", "text")
    monkeypatch.setenv("FAKE_BUZZ_SRT", "﻿1\r\n00:00:01,000 --> 00:00:02,500\r\nhéllo\r\n")
    assert transcribe(tools, settings, audio, tmp_path / "b") == [Cue(1.0, 2.5, "héllo")]


def test_a_missing_buzz_is_a_transcribe_failure(settings, audio, tmp_path):
    gone = Tools(ytdlp=[], buzz=[str(tmp_path / "nope.exe")], ffprobe=[], hub_python=[])
    assert failure(transcribe, gone, settings, audio, tmp_path / "b") == (
        "transcribe", f"Buzz could not be started. The audio is kept at: {audio}")
