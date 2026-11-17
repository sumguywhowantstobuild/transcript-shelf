"""The yt-dlp and FFprobe calls: command shapes, reading the metadata, the downloader.

yt-dlp's output comes from a program acting on strangers' pages, so the tests feed the
readers wrong shapes and the downloader paths that point outside the run folder.
"""

import json
import random
import subprocess
import sys
import time
from pathlib import Path

import pytest

from study_transcriber import download as download_module
from study_transcriber import proc
from study_transcriber.app import ProgressBox
from study_transcriber.console import Progress, render
from study_transcriber.download import (
    StepFailed, VideoInfo, download, download_command, fetch_info, inside_run_dir, metadata_command,
    parse_metadata, platform_for, probe_duration, update_command, update_ytdlp,
)
from study_transcriber.line import MemoryLine
from study_transcriber.startup import Tools

FAKES = Path(__file__).parent / "fakes"
URL = "https://www.youtube.com/watch?v=abc123"
LIVE = "This is a live stream; paste it again once it has ended."
FAILED = ("Could not download that video. It may be private, removed, or the site changed. "
          "Save the video and open it in Buzz instead.")
GLOBAL_FLAGS = [
    ["--ignore-config"], ["--no-plugin-dirs"], ["--no-js-runtimes"], ["--js-runtimes", "deno"],
    ["--no-remote-components"], ["--no-playlist"], ["--playlist-items", "1"], ["--impersonate", "chrome"],
    ["--match-filters", "!is_live"],
]
STALL = "No new data for 5 minutes, so the download was stopped."
UNSTOPPABLE = ("The stuck download could not be stopped. Close this window and open it again; "
               "if links still fail, restart the laptop.")
DOWNLOAD_FLAGS = [["-f", "ba/b"], ["-x"], ["--audio-format", "mp3"], ["--restrict-filenames"],
                  ["--progress"], ["--newline"],
                  ["--progress-template", "download:[st-bytes] %(progress.downloaded_bytes)s"]]
INFO = VideoInfo("youtube", "abc123", "A talk", "A speaker", 84, URL, False)


@pytest.fixture
def tools():
    return Tools(ytdlp=[sys.executable, str(FAKES / "fake_ytdlp.py")], buzz=["buzz"],
                 ffprobe=[sys.executable, str(FAKES / "fake_ffprobe.py")], hub_python=["python"])


@pytest.fixture
def calls(tmp_path, monkeypatch):
    """The fake yt-dlp logs each call here; returns a function that reads them."""
    log = tmp_path / "calls.log"
    monkeypatch.setenv("FAKE_YTDLP_LOG", str(log))
    return lambda: [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def has_flag(command: list[str], flag: list[str]) -> bool:
    return any(command[i:i + len(flag)] == flag for i in range(len(command)))


def failure(call, *args) -> tuple[str, str]:
    with pytest.raises(StepFailed) as raised:
        call(*args)
    return raised.value.step, raised.value.message


def test_platform_mapping():
    keys = ["TikTok", "Facebook", "FacebookReel", "Instagram", "Youtube", "YoutubeTab", "Vimeo"]
    assert [platform_for(k) for k in keys] == [
        "tiktok", "facebook", "facebook", "instagram", "youtube", "youtube", "other"]
    assert platform_for("YOUTUBE") == "youtube" and platform_for("") == "other"


@pytest.mark.parametrize("build", [
    lambda tools, tmp: metadata_command(tools, URL),
    lambda tools, tmp: download_command(tools, URL, tmp, INFO),
])
def test_every_ytdlp_command_holds_every_flag(tools, tmp_path, build):
    command = build(tools, tmp_path)
    assert command[:2] == tools.ytdlp
    for flag in GLOBAL_FLAGS:
        assert has_flag(command, flag), flag
    assert command[-2:] == ["--", URL] and command.count(URL) == 1


def test_metadata_command_prints_json_without_downloading(tools):
    command = metadata_command(tools, URL)
    assert "-j" in command and "--skip-download" in command


def test_download_command_name_and_format(tools, tmp_path):
    command = download_command(tools, URL, tmp_path, INFO)
    for flag in DOWNLOAD_FLAGS:
        assert has_flag(command, flag), flag
    assert has_flag(command, ["--print", "after_move:filepath"])
    template = command[command.index("-o") + 1]
    assert template == str(tmp_path / "youtube-abc123") + ".%(ext)s"


def test_download_commands_keep_every_flag(tools, tmp_path):
    command = download_command(tools, URL, tmp_path, INFO)
    for flag in GLOBAL_FLAGS + DOWNLOAD_FLAGS:
        assert has_flag(command, flag), flag
    assert "--no-progress" not in command  # it would hide the progress lines the limit depends on
    assert command[-2:] == ["--", URL] and command.count(URL) == 1
    assert download_module.PROGRESS_PREFIX == "[st-bytes] "


def test_the_limit_and_the_messages_are_the_agreed_ones():
    assert download_module.DOWNLOAD_STALL_SECONDS == 300
    assert download_module.STALL_MESSAGE == STALL
    assert download_module.UNSTOPPABLE_MESSAGE == UNSTOPPABLE


def test_download_command_cleans_the_id_and_escapes_percent_signs(tools, tmp_path):
    info = VideoInfo("tiktok", "-a/b:c%(x)s", "t", "c", None, URL, False)
    command = download_command(tools, URL, tmp_path / "100%", info)
    template = command[command.index("-o") + 1]
    assert template == str(tmp_path / "100%%" / "tiktok--a_b_c__x_s") + ".%(ext)s"


def test_update_command_isolated(tools):
    command = update_command(tools)
    assert command[:2] == tools.ytdlp
    assert "--ignore-config" in command and "--no-plugin-dirs" in command and command[-1] == "-U"


def test_update_failure_ignored(tools, calls, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_UPDATE_EXIT", "1")
    update_ytdlp(tools)  # does not raise
    info = fetch_info(tools, URL)
    assert info.video_id == "abc123"
    assert [c for c in calls() if "-U" in c] and len(calls()) == 2


def test_update_ignores_a_missing_program():
    update_ytdlp(Tools(ytdlp=[r"C:\no\such\yt-dlp.exe"], buzz=[], ffprobe=[], hub_python=[]))


def test_parse_metadata_reads_the_fields():
    out = json.dumps({"id": "abc123", "extractor_key": "TikTok", "title": "T", "uploader": "U", "channel": "C",
                      "duration": 64.9, "webpage_url": "https://x.example/v", "is_live": False})
    assert parse_metadata(out) == VideoInfo("tiktok", "abc123", "T", "U", 64, "https://x.example/v", False)


def test_parse_metadata_fallbacks():
    base = {"id": "i", "extractor_key": "Youtube"}
    assert parse_metadata(json.dumps({**base, "channel": "C", "creator": "X"})).creator == "C"
    assert parse_metadata(json.dumps({**base, "creator": "X"})).creator == "X"
    info = parse_metadata(json.dumps(base))
    assert info.creator == "" and info.title == "" and info.duration_seconds is None
    assert info.page_url == "" and info.is_live is False
    assert parse_metadata(json.dumps({**base, "uploader": "", "channel": "C"})).creator == "C"


def test_parse_metadata_integer_id_and_original_url():
    info = parse_metadata(json.dumps({"id": 12345, "extractor_key": "Facebook", "original_url": "https://o.example/"}))
    assert info.video_id == "12345" and info.platform == "facebook" and info.page_url == "https://o.example/"


@pytest.mark.parametrize("out", [
    "", "   ", "not json", "[1, 2]", '"text"', "7", "null", "true", "{",
    '{"extractor_key": "Youtube"}',  # no id
    '{"id": "", "extractor_key": "Youtube"}',
    '{"id": null}', '{"id": ["x"]}', '{"id": {"a": 1}}', '{"id": true}', '{"id": 1.5}',
])
def test_parse_metadata_refuses_with_step_failed_only(out):
    assert failure(parse_metadata, out) == ("download", FAILED)


@pytest.mark.parametrize("fields", [
    {"title": 5}, {"title": ["a"]}, {"title": None}, {"uploader": 7, "channel": {"a": 1}, "creator": [1]},
    {"duration": "long"}, {"duration": None}, {"duration": True}, {"duration": [1]}, {"duration": -5},
    {"duration": float("inf")}, {"duration": float("nan")}, {"duration": 1e400},
    {"webpage_url": 5}, {"webpage_url": ["x"]}, {"is_live": "yes"}, {"is_live": 1}, {"extractor_key": 9},
    {"extractor_key": None},
])
def test_parse_metadata_wrong_typed_fields_become_fallbacks(fields):
    out = json.dumps({"id": "abc", "extractor_key": "Youtube", **fields}, allow_nan=True)
    info = parse_metadata(out)  # raises nothing
    assert info.video_id == "abc"
    assert isinstance(info.title, str) and isinstance(info.creator, str) and isinstance(info.page_url, str)
    assert info.duration_seconds is None or (isinstance(info.duration_seconds, int) and info.duration_seconds >= 0)
    assert info.is_live is False
    assert info.platform in {"tiktok", "facebook", "instagram", "youtube", "other"}


def test_parse_metadata_reads_a_whole_number_duration_and_the_live_flag():
    info = parse_metadata(json.dumps({"id": "i", "duration": 90, "is_live": True}))
    assert info.duration_seconds == 90 and info.is_live is True and info.platform == "other"


def test_fetch_info_runs_the_metadata_command(tools, calls):
    info = fetch_info(tools, URL)
    assert info == INFO
    assert calls() == [metadata_command(tools, URL)[len(tools.ytdlp):]]  # the fake logs what follows its script


def test_live_stream_refused(tools, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "live")  # yt-dlp's match filter skips it: no JSON, exit 0
    assert failure(fetch_info, tools, URL) == ("download", LIVE)
    monkeypatch.setenv("FAKE_YTDLP_MODE", "ok")
    monkeypatch.setenv("FAKE_YTDLP_JSON", json.dumps({"id": "i", "extractor_key": "Youtube", "is_live": True}))
    assert failure(fetch_info, tools, URL) == ("download", LIVE)


def test_download_failure_message(tools, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    assert failure(fetch_info, tools, URL) == ("download", FAILED)
    assert failure(download, tools, URL, tmp_path, INFO) == ("download", FAILED)


def test_a_missing_ytdlp_is_a_download_failure(tmp_path):
    gone = Tools(ytdlp=[str(tmp_path / "nope.exe")], buzz=[], ffprobe=[], hub_python=[])
    assert failure(fetch_info, gone, URL) == ("download", FAILED)
    assert failure(download, gone, URL, tmp_path, INFO) == ("download", FAILED)


def test_download_returns_the_printed_file(tools, tmp_path):
    path = download(tools, URL, tmp_path, INFO)
    assert path == tmp_path / "youtube-abc123.mp3" and path.read_bytes() == b"audio"


def test_download_works_in_a_folder_with_a_percent_sign(tools, tmp_path):
    run_dir = tmp_path / "100%"
    path = download(tools, URL, run_dir, INFO)
    assert path == run_dir / "youtube-abc123.mp3" and path.is_file()


def test_download_succeeding_without_printing_a_path_fails(tools, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "path")
    monkeypatch.setenv("FAKE_YTDLP_PATH", "")
    assert failure(download, tools, URL, tmp_path, INFO) == ("download", FAILED)


def outside_paths(tmp_path: Path) -> dict[str, str]:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (tmp_path / "secret.txt").write_text("x")
    (tmp_path / "run-evil").mkdir()
    (tmp_path / "run-evil" / "a.mp3").write_text("x")
    (run_dir / "sub").mkdir()
    return {
        "a file beside the run folder": str(tmp_path / "secret.txt"),
        "a folder whose name starts like the run folder": str(tmp_path / "run-evil" / "a.mp3"),
        "up and out with ..": str(run_dir / ".." / "secret.txt"),
        "the run folder itself": str(run_dir),
        "a folder inside it": str(run_dir / "sub"),
        "a file that does not exist": str(run_dir / "missing.mp3"),
        "a relative path": "secret.txt",
        "a device name": "NUL",
    }


@pytest.mark.parametrize("label", [
    "a file beside the run folder", "a folder whose name starts like the run folder", "up and out with ..",
    "the run folder itself", "a folder inside it", "a file that does not exist", "a relative path",
    "a device name",
])
def test_download_refuses_a_printed_path_outside_the_run_folder(tools, tmp_path, monkeypatch, label):
    printed = outside_paths(tmp_path)[label]
    monkeypatch.setenv("FAKE_YTDLP_MODE", "path")
    monkeypatch.setenv("FAKE_YTDLP_PATH", printed)
    run_dir = tmp_path / "run"
    assert failure(download, tools, URL, run_dir, INFO) == ("download", FAILED)


def test_inside_run_dir_gives_none_for_values_a_path_cannot_hold(tmp_path):
    for printed in ("a\x00.mp3", "", "   ", "\x00", "C:\\a|b?.mp3", "x" * 5000):
        assert inside_run_dir(tmp_path, printed) is None, repr(printed)


def test_download_refuses_a_link_that_leads_out_of_the_run_folder(tools, tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "a.mp3").write_text("x")
    link = run_dir / "link"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("could not make a junction on this machine")
    monkeypatch.setenv("FAKE_YTDLP_MODE", "path")
    monkeypatch.setenv("FAKE_YTDLP_PATH", str(link / "a.mp3"))
    assert failure(download, tools, URL, run_dir, INFO) == ("download", FAILED)


def test_download_takes_the_last_printed_line(tools, tmp_path, monkeypatch):
    good = tmp_path / "ok.mp3"
    good.write_text("x")
    monkeypatch.setenv("FAKE_YTDLP_MODE", "path")
    monkeypatch.setenv("FAKE_YTDLP_PATH", "a stray line\n" + str(good))
    assert download(tools, URL, tmp_path, INFO) == good


# -- the limit: progress, stalls, and a long conversion -----------------------------------------------


def test_download_progress_reaches_the_box(tools, tmp_path, monkeypatch):
    # Only a whole number bigger than the last one is progress; the rest is dropped before it gets anywhere.
    monkeypatch.setenv("FAKE_YTDLP_PROGRESS", "1024,NA,1024,500,rubbish,3400000")
    ln = MemoryLine()
    ln.add(URL, "")
    ln.next()
    box = ProgressBox()
    box.set(Progress("download", 0.0, None))
    counts: list[int] = []

    def on_bytes(count: int) -> None:
        counts.append(count)
        box.set_bytes(count)

    path = download(tools, URL, tmp_path, INFO, on_bytes=on_bytes)
    assert path == tmp_path / "youtube-abc123.mp3"
    assert counts == [1024, 3400000]
    assert box.get() == Progress("download", 0.0, None, 3400000)
    assert "  download, 0:12, 3.4 MB so far" in render(ln.snapshot(), box.get(), [], "", now=12, width=80)


def test_download_stall_fails_with_message(tools, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "stall")
    monkeypatch.setenv("FAKE_YTDLP_PROGRESS", "1024,2048")
    counts: list[int] = []
    started = time.monotonic()
    assert failure(lambda: download(tools, URL, tmp_path, INFO, on_bytes=counts.append, stall_seconds=0.5,
                                    tick=0.05, kill_wait=5)) == ("download", STALL)
    assert time.monotonic() - started < 15
    assert counts == [1024, 2048]
    assert (tmp_path / "ytdlp-download.err").is_file()  # what yt-dlp said on stderr is kept for diagnosis


def test_long_conversion_after_download_not_stopped(tools, tmp_path, monkeypatch):
    # No byte lines after the download is done, and the file grows for much longer than the limit.
    monkeypatch.setenv("FAKE_YTDLP_MODE", "convert")
    monkeypatch.setenv("FAKE_YTDLP_PROGRESS", "1000,2000")
    counts: list[int] = []
    started = time.monotonic()
    path = download(tools, URL, tmp_path, INFO, on_bytes=counts.append, stall_seconds=0.8, tick=0.05, kill_wait=5)
    assert time.monotonic() - started > 0.8  # it ran past the limit, so the growth really held it off
    assert path == tmp_path / "youtube-abc123.mp3" and path.stat().st_size > len(b"audio")
    assert counts == [1000, 2000]


def scripted(monkeypatch, script=None, result=None, error=None):
    """Replace the watched runner in ``download`` with one that runs ``script(on_line, alive)`` and answers
    ``result`` (or raises ``error``); returns what it was called with."""
    called: dict = {}

    def fake(cmd, env, cwd, stderr_path, on_line, stall_seconds, **kwargs):
        called.update(cmd=cmd, env=env, cwd=cwd, stderr_path=stderr_path, stall_seconds=stall_seconds, kwargs=kwargs)
        if script:
            script(on_line, kwargs.get("alive"))
        if error:
            raise error
        return result or proc.WatchedResult(0, False, False)

    monkeypatch.setattr(download_module, "run_watched", fake)
    return called


def test_download_runs_the_watched_runner_with_its_defaults_and_passes_the_watch_settings_on(
        tools, tmp_path, monkeypatch):
    def script(on_line, alive):
        on_line(str(tmp_path / "a.mp3"))

    (tmp_path / "a.mp3").write_text("x")
    called = scripted(monkeypatch, script)
    assert download(tools, URL, tmp_path, INFO) == tmp_path / "a.mp3"
    assert called["cmd"] == download_command(tools, URL, tmp_path, INFO)
    assert called["env"] is None and called["cwd"] is None and called["stall_seconds"] == 300
    assert called["stderr_path"] == tmp_path / "ytdlp-download.err"
    assert set(called["kwargs"]) == {"alive"}
    clock = lambda: 1.0  # noqa: E731
    called = scripted(monkeypatch, script)
    download(tools, URL, tmp_path, INFO, stall_seconds=9, clock=clock, tick=0.5, kill_wait=7)
    assert called["stall_seconds"] == 9
    assert called["kwargs"]["clock"] is clock and called["kwargs"]["tick"] == 0.5 and called["kwargs"]["kill_wait"] == 7


def test_download_makes_the_run_folder_for_the_error_file(tools, tmp_path, monkeypatch):
    called = scripted(monkeypatch, lambda on_line, alive: on_line("nothing useful"))
    run_dir = tmp_path / "not" / "yet"
    assert failure(download, tools, URL, run_dir, INFO) == ("download", FAILED)
    assert called["stderr_path"].parent.is_dir()


def test_download_counts_only_whole_growing_byte_numbers_as_progress(tools, tmp_path, monkeypatch):
    good = tmp_path / "a.mp3"
    good.write_text("x")
    answers: list[bool] = []
    counts: list[int] = []

    def script(on_line, alive):
        for line in ["[st-bytes] 0", "[st-bytes] 1024", "[st-bytes] 1024", "[st-bytes] 512", "[st-bytes] NA",
                     "[st-bytes] ", "[st-bytes] 12x", "[st-bytes] -5", "[st-bytes] 1.5", "[st-bytes]  2048",
                     "[st-bytes] ٣٠", "[st-bytes] " + "9" * 5000, "[st-bytes] 2048", "[st-bytes]2049",
                     "a stray line", "", str(good), "[st-bytes] 9999"]:
            answers.append(on_line(line))

    scripted(monkeypatch, script)
    assert download(tools, URL, tmp_path, INFO, on_bytes=counts.append) == good  # the last real line, not progress
    assert counts == [0, 1024, 2048, 9999]
    # Progress: the first number, and each bigger one. Not progress: repeats, smaller numbers, NA, anything that is
    # not plain digits (a sign, a dot, a space, other scripts' digits, thousands of digits), and every other line.
    assert answers == [True, True] + [False] * 10 + [True] + [False] * 4 + [True]


def test_progress_lines_fuzz_only_plain_growing_numbers_pass_and_none_is_slow(tools, tmp_path, monkeypatch):
    rng = random.Random(11)
    alphabet = "0123456789" * 3 + "abcXYZ .,-+_\t٣²٠１NA%\x00\x1b"
    lines = [download_module.PROGRESS_PREFIX + "".join(rng.choice(alphabet) for _ in range(rng.choice([0, 1, 3, 8, 16, 40, 5000])))
             for _ in range(5000)]
    lines += [f"[st-bytes] {n}" for n in (1, 2, 2, 3, 10**15, 10**14)]
    heard: list[int] = []
    slowest = 0.0
    wrong: list[str] = []

    def script(on_line, alive):
        nonlocal slowest
        best = -1
        for line in lines:
            started = time.perf_counter()
            answer = on_line(line)
            slowest = max(slowest, time.perf_counter() - started)
            rest = line[len(download_module.PROGRESS_PREFIX):]
            plain = rest.isascii() and rest.isdigit() and len(rest) <= 15
            expected = plain and int(rest) > best
            best = int(rest) if expected else best
            if answer is not expected:
                wrong.append(line[:40])

    scripted(monkeypatch, script)
    failure(download, tools, URL, tmp_path, INFO, heard.append)  # no path printed: a failed download
    assert wrong == [] and slowest < 0.05
    assert heard == sorted(heard) and len(set(heard)) == len(heard)  # only growing numbers were passed on


def test_download_alive_follows_the_run_folder_after_the_first_progress_line(tools, tmp_path, monkeypatch):
    (tmp_path / "first.part").write_bytes(b"x" * 100)
    steps: list[bool] = []

    def script(on_line, alive):
        steps.append(alive())  # before any progress line: never alive, however big the folder is
        on_line("[st-bytes] 1")
        steps.append(alive())  # the first look: more than anything seen so far
        steps.append(alive())  # the same total
        (tmp_path / "out.mp3").write_bytes(b"y" * 10)
        steps.append(alive())  # a file started: bigger
        (tmp_path / "ytdlp-download.err").write_bytes(b"e" * 500)
        steps.append(alive())  # yt-dlp's own error file growing is not data
        (tmp_path / "first.part").unlink()
        steps.append(alive())  # the source file removed after conversion: smaller
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "deep.bin").write_bytes(b"z" * 1000)
        steps.append(alive())  # only files directly in the folder count
        (tmp_path / "out.mp3").write_bytes(b"y" * 90)
        steps.append(alive())  # smaller than the biggest total seen
        (tmp_path / "out.mp3").write_bytes(b"y" * 150)
        steps.append(alive())  # bigger than the biggest total seen

    scripted(monkeypatch, script)
    failure(download, tools, URL, tmp_path, INFO)  # no path was printed: a failed download, and not the point
    assert steps == [False, True, False, True, False, False, False, False, True]


def test_download_alive_is_false_when_the_folder_cannot_be_read(tools, tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    steps: list[bool] = []

    def script(on_line, alive):
        on_line("[st-bytes] 1")
        run_dir.rmdir()
        steps.append(alive())

    scripted(monkeypatch, script)
    failure(download, tools, URL, run_dir, INFO)
    assert steps == [False]


@pytest.mark.parametrize("answer, error, expected", [
    ((None, True, True), None, UNSTOPPABLE),
    ((0, True, True), None, UNSTOPPABLE),  # unstoppable is checked before stalled and before the code
    ((1, True, False), None, STALL),
    ((0, True, False), None, STALL),  # a stall is a failure even when the program exited 0 after the kill
    ((1, False, False), None, FAILED),
    (None, FileNotFoundError("no yt-dlp"), FAILED),
])
def test_download_result_messages_in_order(tools, tmp_path, monkeypatch, answer, error, expected):
    good = tmp_path / "a.mp3"
    good.write_text("x")
    result = proc.WatchedResult(*answer) if answer else None
    scripted(monkeypatch, lambda on_line, alive: on_line(str(good)), result=result, error=error)
    assert failure(download, tools, URL, tmp_path, INFO) == ("download", expected)


def test_probe_duration(tools, tmp_path, monkeypatch):
    audio = tmp_path / "a.mp3"
    assert probe_duration(tools, audio) == 64  # the fake prints 64.9
    monkeypatch.setenv("FAKE_FFPROBE_EXIT", "1")
    assert probe_duration(tools, audio) is None
    monkeypatch.setenv("FAKE_FFPROBE_EXIT", "0")
    for printed in ("N/A", " ", "nan", "inf", "-3"):  # (Windows treats an empty variable as unset)
        monkeypatch.setenv("FAKE_FFPROBE_OUT", printed)
        assert probe_duration(tools, audio) is None, printed


def test_probe_duration_with_a_missing_program(tmp_path):
    gone = Tools(ytdlp=[], buzz=[], ffprobe=[str(tmp_path / "nope.exe")], hub_python=[])
    assert probe_duration(gone, tmp_path / "a.mp3") is None
