"""The yt-dlp and FFprobe calls: command shapes, reading the metadata, the downloader.

yt-dlp's output comes from a program acting on strangers' pages, so the tests feed the
readers wrong shapes and the downloader paths that point outside the run folder.
"""

import json
import random
import shutil
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from test_xpost import dump, x_answer
from transcript_shelf import download as download_module
from transcript_shelf import proc
from transcript_shelf.progress import Progress, ProgressBox, now_view
from transcript_shelf.download import (
    FAILED_MESSAGE, LOGIN_MESSAGE, NO_VIDEO_MESSAGE, REMOVED_MESSAGE, RETRY_WAIT_SECONDS, SITE_CHANGED_MESSAGE,
    LinksToArticle, NoVideo, StepFailed, VideoInfo, download, download_command, download_reason, fetch_info,
    inside_run_dir,
    check_length, format_length, length_mismatch, metadata_command, parse_metadata, platform_for, probe_duration,
    post_pages, post_pages_command, update_command, update_ytdlp,
)
from transcript_shelf.line import MemoryLine
from transcript_shelf.startup import Tools

FAKES = Path(__file__).parent / "fakes"
URL = "https://www.youtube.com/watch?v=abc123"
LIVE = "This is a live stream; paste it again once it has ended."
FAILED = "Could not download that video. It may be private, removed, or the site changed."
REMOVED = "Could not download that video: it was removed or is private."
LOGIN = "Could not download that video: it needs a login."
SITE_CHANGED = "Could not download that video: the site changed; try again tomorrow."
GLOBAL_FLAGS = [
    ["--ignore-config"], ["--no-plugin-dirs"], ["--no-js-runtimes"], ["--js-runtimes", "deno"],
    ["--no-remote-components"], ["--no-playlist"], ["--playlist-items", "1"], ["--impersonate", "chrome"],
    ["--match-filters", "!is_live"],
]
STALL = "No new data for 5 minutes, so the download was stopped."
UNSTOPPABLE = ("The stuck download could not be stopped. Close this window and open it again; "
               "if links still fail, restart the laptop.")
DOWNLOAD_FLAGS = [["-f", "ba/b"], ["-x"], ["--audio-format", "best"], ["--restrict-filenames"],
                  ["--progress"], ["--newline"],
                  ["--progress-template", "download:[st-bytes] %(progress.downloaded_bytes)s"]]
# TikTok's own audio-only format is the post's attached song, so TikTok asks for the video stream with its sound
# first, and for sound only just when the web offers nothing else (the length check guards that case).
TIKTOK_DOWNLOAD_FLAGS = [["-f", "b/ba"], *DOWNLOAD_FLAGS[1:]]
LENGTH = "The sound the site sent ({sound}) doesn't match the video's length ({video}), so it wasn't transcribed."
INFO = VideoInfo("youtube", "abc123", "A talk", "A speaker", 84, URL, False)


@pytest.fixture
def tools():
    return Tools(ytdlp=[sys.executable, str(FAKES / "fake_ytdlp.py")], engine=["engine"], engine_dir=Path("engine"),
                 ffprobe=[sys.executable, str(FAKES / "fake_ffprobe.py")])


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


def format_of(command: list[str]) -> list[str]:
    return [command[i + 1] for i, word in enumerate(command) if word == "-f"]


def test_tiktok_downloads_the_video_stream_not_a_song(tools, tmp_path):
    info = VideoInfo("tiktok", "7706938234302893318", "t", "c", 68, URL, False)
    command = download_command(tools, URL, tmp_path, info)
    # one format request: the best with video and sound first; audio-only only after it, never first
    assert format_of(command) == ["b/ba"]
    for flag in TIKTOK_DOWNLOAD_FLAGS:
        assert has_flag(command, flag), flag  # the sound kept as it came, and every other flag, as elsewhere
    assert command[-2:] == ["--", URL] and command.count(URL) == 1


@pytest.mark.parametrize("platform", ["youtube", "instagram", "facebook", "x", "other", "", "TikTok", "tiktok2"])
def test_other_platforms_keep_sound_only(tools, tmp_path, platform):
    """Only the exact name ``tiktok`` (as ``platform_for`` gives it) gets the video stream."""
    info = VideoInfo(platform, "abc123", "t", "c", 84, URL, False)
    command = download_command(tools, URL, tmp_path, info)
    assert format_of(command) == ["ba/b"]
    for flag in DOWNLOAD_FLAGS:
        assert has_flag(command, flag), flag


def test_the_format_follows_the_platform_yt_dlp_names(tools, tmp_path):
    """From extractor key to command: TikTok's extractors (and only those) ask for the video stream."""
    for key, expected in [("TikTok", ["b/ba"]), ("TikTokUser", ["b/ba"]), ("Youtube", ["ba/b"]),
                          ("Instagram", ["ba/b"]), ("Facebook", ["ba/b"]), ("Twitter", ["ba/b"]), ("", ["ba/b"])]:
        info = VideoInfo(platform_for(key), "abc123", "t", "c", 84, URL, False)
        assert format_of(download_command(tools, URL, tmp_path, info)) == expected, key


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


def recording_run(monkeypatch, out=""):
    """Replace ``download.run`` with a recorder that answers ``out`` and never starts anything; returns its calls."""
    seen: list[dict] = []

    def fake(cmd, env=None, cwd=None, input_text=None, timeout=None):
        seen.append({"cmd": cmd, "env": env, "cwd": cwd})
        return proc.Result(0, out, "")

    monkeypatch.setattr(download_module, "run", fake)
    return seen


def test_every_ytdlp_run_starts_in_the_apps_own_folder_not_the_shells(tools, tmp_path, monkeypatch):
    """The update and the metadata call (the download itself is in the watched-runner test below) start in the folder the
    app keeps (``Tools.home``), so yt-dlp's own look for FFmpeg and Deno never meets the shell's folder."""
    tools = replace(tools, home=tmp_path / "home")
    seen = recording_run(monkeypatch, json.dumps({"id": "abc123", "extractor_key": "Youtube", "title": "T"}))
    update_ytdlp(tools)
    fetch_info(tools, URL)
    assert [call["cmd"][-1] for call in seen] == ["-U", URL]  # both calls were seen
    assert [call["cwd"] for call in seen] == [tmp_path / "home"] * 2


def test_a_retried_metadata_call_starts_in_the_same_folder(tools, tmp_path, monkeypatch):
    tools = replace(tools, home=tmp_path / "home")
    seen: list = []
    answers = [proc.Result(1, "", "HTTP Error 503"), proc.Result(0, json.dumps({"id": "i", "extractor_key": "Youtube"}), "")]

    def fake(cmd, env=None, cwd=None, input_text=None, timeout=None):
        seen.append(cwd)
        return answers.pop(0)

    monkeypatch.setattr(download_module, "run", fake)
    fetch_info(tools, URL, sleep=lambda seconds: None)
    assert seen == [tmp_path / "home"] * 2


def test_the_tools_made_from_the_settings_start_yt_dlp_in_the_settings_home(tmp_path):
    from transcript_shelf.settings import Settings
    from transcript_shelf.startup import tools_from

    settings = Settings(transcripts=tmp_path / "t", transcripts_remote="", engine=tmp_path / "engine",
                        ytdlp=tmp_path / "yt-dlp.exe", word_list="x.", home=tmp_path / "home")
    assert tools_from(settings, which=lambda name: None).home == tmp_path / "home"


def test_update_ignores_a_missing_program():
    update_ytdlp(Tools(ytdlp=[r"C:\no\such\yt-dlp.exe"], engine=[], engine_dir=Path("engine"), ffprobe=[]))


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
    gone = Tools(ytdlp=[str(tmp_path / "nope.exe")], engine=[], engine_dir=tmp_path, ffprobe=[])
    assert failure(fetch_info, gone, URL) == ("download", FAILED)
    assert failure(download, gone, URL, tmp_path, INFO) == ("download", FAILED)


def test_download_returns_the_printed_file(tools, tmp_path):
    path = download(tools, URL, tmp_path, INFO)
    assert path == tmp_path / "youtube-abc123.opus" and path.read_bytes() == b"audio"


def test_download_works_in_a_folder_with_a_percent_sign(tools, tmp_path):
    run_dir = tmp_path / "100%"
    path = download(tools, URL, run_dir, INFO)
    assert path == run_dir / "youtube-abc123.opus" and path.is_file()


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
    assert path == tmp_path / "youtube-abc123.opus"
    assert counts == [1024, 3400000]
    assert box.get() == Progress("download", 0.0, None, 3400000)
    view = now_view(box.get(), ("", ""), 12.0, False)
    assert (view.elapsed, view.detail) == ("download · 0:12", "3.4 MB so far")


def test_download_stall_fails_with_message(tools, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "stall")
    monkeypatch.setenv("FAKE_YTDLP_PROGRESS", "1024,2048")
    counts: list[int] = []
    started = time.monotonic()
    # 3 s, not less: the limit also covers the fake yt-dlp's Python starting, which takes seconds on a cold start
    # under load (this test failed that way on 2026-11-20 and passed alone).
    assert failure(lambda: download(tools, URL, tmp_path, INFO, on_bytes=counts.append, stall_seconds=3,
                                    tick=0.05, kill_wait=5)) == ("download", STALL)
    assert time.monotonic() - started < 20
    assert counts == [1024, 2048]
    assert (tmp_path / "ytdlp-download.err").is_file()  # what yt-dlp said on stderr is kept for diagnosis


def test_long_conversion_after_download_not_stopped(tools, tmp_path, monkeypatch):
    # No byte lines after the download is done, and the file grows for much longer than the limit.
    monkeypatch.setenv("FAKE_YTDLP_MODE", "convert")
    monkeypatch.setenv("FAKE_YTDLP_PROGRESS", "1000,2000")
    monkeypatch.setenv("FAKE_YTDLP_CONVERT_STEPS", "45")  # 4.5 s of growth, past the 3 s limit
    counts: list[int] = []
    started = time.monotonic()
    # 3 s, not less: the limit also covers the fake yt-dlp's Python starting, seconds on a cold start under load.
    path = download(tools, URL, tmp_path, INFO, on_bytes=counts.append, stall_seconds=3, tick=0.05, kill_wait=5)
    assert time.monotonic() - started > 3  # it ran past the limit, so the growth really held it off
    assert path == tmp_path / "youtube-abc123.opus" and path.stat().st_size > len(b"audio")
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
    tools = replace(tools, home=tmp_path / "home")  # the app's own folder: where yt-dlp starts, not in the shell's folder

    def script(on_line, alive):
        on_line(str(tmp_path / "a.mp3"))

    (tmp_path / "a.mp3").write_text("x")
    called = scripted(monkeypatch, script)
    assert download(tools, URL, tmp_path, INFO) == tmp_path / "a.mp3"
    assert called["cmd"] == download_command(tools, URL, tmp_path, INFO)
    assert called["env"] is None and called["cwd"] == tools.home == tmp_path / "home" and called["stall_seconds"] == 300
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
    assert probe_duration(tools, audio) == 84  # the fake prints 84.4, the length the fake yt-dlp's video has
    monkeypatch.setenv("FAKE_FFPROBE_OUT", "64.9")
    assert probe_duration(tools, audio) == 64
    monkeypatch.setenv("FAKE_FFPROBE_EXIT", "1")
    assert probe_duration(tools, audio) is None
    monkeypatch.setenv("FAKE_FFPROBE_EXIT", "0")
    for printed in ("N/A", " ", "nan", "inf", "-3"):  # (Windows treats an empty variable as unset)
        monkeypatch.setenv("FAKE_FFPROBE_OUT", printed)
        assert probe_duration(tools, audio) is None, printed


def test_the_probe_reads_a_playlist_in_a_downloads_place_as_nothing(tmp_path):
    """With the real FFprobe: a site can send a playlist or a list of files under a sound file's name. The probe refuses it
    before it opens what it names (and a plain look would open it), while a real sound still gives its length."""
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg is not installed here")
    real = Tools(ytdlp=[], engine=[], engine_dir=tmp_path, ffprobe=["ffprobe"])
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=2",
                    str(tmp_path / "secret.mp3")], check=True)
    assert probe_duration(real, tmp_path / "secret.mp3") == 2
    trap = tmp_path / "x.m4a"
    trap.write_text("ffconcat version 1.0\nfile secret.mp3\nduration 2\n", encoding="utf-8")
    plain = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                            "default=noprint_wrappers=1:nokey=1", str(trap)], capture_output=True, text=True)
    assert plain.stdout.startswith("2.")  # without the limits it reads the other file
    assert probe_duration(real, trap) is None


def test_a_probe_that_hangs_is_stopped_and_gives_no_length(tools, tmp_path, monkeypatch):
    assert download_module._PROBE_SECONDS == 30  # the real limit, before the test shortens it
    monkeypatch.setattr(download_module, "_PROBE_SECONDS", 1)
    monkeypatch.setenv("FAKE_FFPROBE_SLEEP", "30")
    started = time.monotonic()
    assert probe_duration(tools, tmp_path / "a.mp3") is None
    assert time.monotonic() - started < 20  # stopped near the limit, not after the 30 s the fake sleeps


def test_probe_duration_with_a_missing_program(tmp_path):
    gone = Tools(ytdlp=[], engine=[], engine_dir=tmp_path, ffprobe=[str(tmp_path / "nope.exe")])
    assert probe_duration(gone, tmp_path / "a.mp3") is None


# --- the downloaded sound must be about as long as the video -------------------------------------

# (video seconds, sound seconds, does the check refuse it): the allowed gap is max(5 s, 15 % of the video), and a
# gap exactly that big is still allowed.
LENGTH_CASES = [
    (68, 120, True),     # a real TikTok: a 2 minute song for a 68 s video
    (68, 68, False), (68, 72, False), (68, 64, False),
    (20, 25, False), (20, 26, True), (20, 15, False), (20, 14, True),   # short video: the 5 s floor decides
    (33, 38, False), (33, 39, True),                                    # 15 % is 4.95 s, so the floor is still 5
    (34, 39, False), (34, 40, True),                                    # 15 % is 5.1 s: a gap of 5 passes, 6 fails
    (40, 46, False), (40, 47, True), (40, 34, False), (40, 33, True),   # 15 % is 6 s exactly
    (100, 115, False), (100, 116, True), (100, 85, False), (100, 84, True),   # 15 s exactly
    (3600, 4140, False), (3600, 4141, True), (3600, 3060, False), (3600, 3059, True),
    (68, 0, True),       # an empty file for a real video
]


@pytest.mark.parametrize("video, sound, refused", LENGTH_CASES)
def test_length_check_boundaries(video, sound, refused):
    assert length_mismatch(video, sound) is refused


def test_length_check_follows_the_rule_everywhere():
    """Every pair in a grid against max(5 s, 15 %) worked out in whole numbers; the count proves the grid ran."""
    checked = refused = 0
    for video in range(1, 301):
        for sound in range(0, 2 * video + 12):
            expected = abs(sound - video) * 100 > max(500, 15 * video)
            assert length_mismatch(video, sound) is expected, (video, sound)
            checked += 1
            refused += expected
    assert checked > 50000 and refused > 10000 and checked - refused > 10000


@pytest.mark.parametrize("video, sound", [(None, 120), (68, None), (None, None), (0, 120), (0, 0)])
def test_length_check_is_skipped_when_a_length_is_unknown(video, sound):
    assert length_mismatch(video, sound) is False
    assert check_length(video, sound) is None


@pytest.mark.parametrize("seconds, words", [
    (0, "0:00"), (5, "0:05"), (68, "1:08"), (120, "2:00"), (599, "9:59"), (600, "10:00"), (3599, "59:59"),
    (3600, "1:00:00"), (3723, "1:02:03"), (36000, "10:00:00"),
])
def test_length_is_shown_as_minutes_and_seconds_or_from_an_hour_as_hours(seconds, words):
    assert format_length(seconds) == words


def test_a_sound_of_the_wrong_length_fails_the_download_step_with_the_agreed_words():
    assert download_module.LENGTH_MESSAGE == LENGTH
    assert failure(check_length, 68, 120) == (
        "download", "The sound the site sent (2:00) doesn't match the video's length (1:08), so it wasn't transcribed.")
    assert failure(check_length, 3723, 68) == (
        "download", "The sound the site sent (1:08) doesn't match the video's length (1:02:03), "
                    "so it wasn't transcribed.")
    assert check_length(68, 72) is None


# --- clearer failures and the one retry ----------------------------------------------------------
# The sample texts below are yt-dlp 2026.10.26's own wording (its source files are named beside each phrase
# table in download.py); the five-hundreds one is the shape a real "Unable to download webpage" error has.

BUG_REPORT = ("; please report this issue on  https://github.com/yt-dlp/yt-dlp/issues?q= , filling out the "
              "appropriate issue template. Confirm you are on the latest version using  yt-dlp -U")
COOKIES_HINT = ("Use --cookies-from-browser or --cookies for the authentication. See  "
                "https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp  for how to manually pass "
                "cookies. Also see  https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies  "
                "for tips on effectively exporting YouTube cookies")
# A network error is "expected" in yt-dlp (utils/_utils.py ExtractorError), so it carries no bug-report sentence.
HTTP_503 = ("ERROR: [TikTok] 7696244076152229151: Unable to download webpage: HTTP Error 503: Service Unavailable "
            "(caused by <HTTPError 503: Service Unavailable>)")
HTTP_403 = ("ERROR: [Instagram] DRk3xYzAbCd: Unable to download webpage: HTTP Error 403: Forbidden "
            "(caused by <HTTPError 403: Forbidden>)")
OFFLINE = ("ERROR: [youtube] abc123: Unable to download webpage: <urlopen error [Errno 11001] getaddrinfo failed> "
           "(caused by TransportError('<urlopen error [Errno 11001] getaddrinfo failed>'))")
TIMED_OUT = ("ERROR: [TikTok] 7696244076152229151: Unable to download API page: The read operation timed out "
             "(caused by TransportError('The read operation timed out'))")


def test_the_message_constants():
    assert (FAILED_MESSAGE, REMOVED_MESSAGE, LOGIN_MESSAGE, SITE_CHANGED_MESSAGE) == (
        FAILED, REMOVED, LOGIN, SITE_CHANGED)
    assert RETRY_WAIT_SECONDS == 5
    assert "Buzz" not in FAILED_MESSAGE


@pytest.mark.parametrize("stderr", [
    "ERROR: [youtube] abc123: Private video. Sign in if you've been granted access to this video. " + COOKIES_HINT,
    "ERROR: [youtube] abc123: Video unavailable. This video has been removed by the uploader",
    "ERROR: [youtube] abc123: Video unavailable",
    "ERROR: [youtube] abc123: This video has been removed for violating YouTube's policy on hate speech.",
    "ERROR: [youtube] abc123: This video is no longer available because the YouTube account associated with "
    "this video has been terminated.",
    "ERROR: [youtube] abc123: This video does not exist.",
    "ERROR: [TikTok] 7696244076152229151: You do not have permission to view this post. "
    "Log into an account that has access. " + COOKIES_HINT,
    "ERROR: [TikTok] 7696244076152229151: Video not available, status code 10000",
    "ERROR: [Instagram] DRk3xYzAbCd: This content is only available for registered users who follow this "
    "account. " + COOKIES_HINT,
    "ERROR: [facebook] 123: The video is not available, Facebook said: \"This video isn't available any more\"",
    "ERROR: [twitter] 1990000000000000000: Requested tweet is unavailable",
    "ERROR: [twitter] 1990000000000000000: You are not authorized to view this protected tweet. " + COOKIES_HINT,
    "ERROR: [twitter] 1990000000000000000: Twitter API says: Account suspended",
    "ERROR: [twitter] 1: Broadcast no longer exists",
    "ERROR: [TikTok] 7696244076152229151: Unable to download webpage: HTTP Error 404: Not Found "
    "(caused by <HTTPError 404: Not Found>)" + BUG_REPORT,
    "error: [YOUTUBE] ABC: PRIVATE VIDEO. SIGN IN IF YOU'VE BEEN GRANTED ACCESS",
    "Private video. Sign in if you've been granted access to this video.",
])
def test_download_reason_private(stderr):
    assert download_reason(stderr) == REMOVED_MESSAGE


@pytest.mark.parametrize("stderr", [
    "ERROR: [Instagram] DRk3xYzAbCd: You need to log in to access this content. " + COOKIES_HINT,
    "ERROR: [TikTok] 7696244076152229151: TikTok is requiring login for access to this content. " + COOKIES_HINT,
    "ERROR: [TikTok] 7696244076152229151: This post may not be comfortable for some audiences. Log in for "
    "access. " + COOKIES_HINT,
    "ERROR: [youtube] abc123: Sign in to confirm you’re not a bot. " + COOKIES_HINT,
    "ERROR: [youtube] abc123: Sign in to confirm your age. " + COOKIES_HINT,
    "ERROR: [twitter] 1990000000000000000: NSFW tweet requires authentication. " + COOKIES_HINT,
    "ERROR: [facebook] 123: This video is only available for registered users. " + COOKIES_HINT,
    "ERROR: [facebook] 123: Login details are needed to download this content",
    "ERROR: [Instagram] DRk3xYzAbCd: Instagram sent an empty media response. Check if this post is accessible in "
    "your browser without being logged-in. If it is not, then use --cookies-from-browser or --cookies for the "
    "authentication." + BUG_REPORT,
])
def test_download_reason_login(stderr):
    assert download_reason(stderr) == LOGIN_MESSAGE


@pytest.mark.parametrize("stderr", [
    "ERROR: [TikTok] 7696244076152229151: Unable to extract aweme detail info" + BUG_REPORT,
    "ERROR: [facebook] 123: Cannot parse data" + BUG_REPORT,
    "ERROR: [TikTok] 7696244076152229151: Unexpected response from webpage request" + BUG_REPORT,
    "ERROR: [youtube] abc123: Requested format is not available. Use --list-formats for a list of available formats",
    "ERROR: [twitter] 1: Could not retrieve guest token",
    "ERROR: [TikTok] 7696244076152229151: Unable to solve JS challenge",
    "ERROR: [generic] Something nobody has seen before" + BUG_REPORT,
    # a page that came back but would not parse is the site's doing, not the network's (no colon after the note)
    "ERROR: [TikTok] 7696244076152229151: Unable to download API page (caused by JSONDecodeError('Expecting "
    "value: line 1 column 1 (char 0)'))" + BUG_REPORT,
    # a video id that holds a reason's word is not text yt-dlp said
    "ERROR: [youtube] abcloginxyz: Unable to extract player response" + BUG_REPORT,
    "ERROR: [youtube] abcloginxyz: Unable to extract player response",
])
def test_download_reason_site_changed(stderr):
    assert download_reason(stderr) == SITE_CHANGED_MESSAGE


@pytest.mark.parametrize("stderr", [
    OFFLINE, TIMED_OUT, HTTP_503, HTTP_403,
    "ERROR: [youtube] abc123: Unable to download webpage: <urlopen error timed out> "
    "(caused by TransportError('<urlopen error timed out>'))",
    "ERROR: [youtube] abc123: Unable to download webpage: <urlopen error [WinError 10060] A connection attempt "
    "failed because the connected party did not properly respond after a period of time, or established "
    "connection failed because connected host has failed to respond>",
    "ERROR: [youtube] abc123: Unable to download webpage: <urlopen error [WinError 10061] No connection could be "
    "made because the target machine actively refused it>",
    "ERROR: [youtube] abc123: Unable to download webpage: ('Connection aborted.', ConnectionResetError(10054, "
    "'An existing connection was forcibly closed by the remote host', None, 10054, None))",
    "ERROR: [youtube] abc123: Unable to download JSON metadata: <urlopen error [Errno 11001] getaddrinfo failed>",
    "ERROR: [youtube] abc123: Unable to download webpage: <urlopen error [SSL: CERTIFICATE_VERIFY_FAILED] "
    "certificate verify failed: unable to get local issuer certificate (_ssl.c:1006)>" + BUG_REPORT,
    "ERROR: [youtube] abc123: Unable to download webpage: Tunnel connection failed: 502 Bad Gateway" + BUG_REPORT,
    # a network failure that also carries the bug-report sentence is still the network's doing
    "ERROR: [TikTok] 7696244076152229151: Unable to download webpage: <urlopen error [Errno 11001] getaddrinfo "
    "failed>" + BUG_REPORT,
    # a download that dies half way, after the extractor worked (the downloader's own wording)
    "ERROR: unable to download video data: <urlopen error [WinError 10054] An existing connection was forcibly "
    "closed by the remote host>",
    "ERROR: [youtube] abc123: Network is unreachable",
])
def test_download_reason_offline_is_general_not_site_changed(stderr):
    assert download_reason(stderr) == FAILED_MESSAGE


def test_download_reason_removed_and_login_win_over_network_text():
    gone = "ERROR: [TikTok] 7696244076152229151: Unable to download webpage: HTTP Error 404: Not Found"
    assert download_reason(gone) == REMOVED_MESSAGE
    assert download_reason(gone + "\nERROR: [x] <urlopen error timed out>") == REMOVED_MESSAGE
    login = "ERROR: [Instagram] DRk3xYzAbCd: You need to log in to access this content. <urlopen error timed out>"
    assert download_reason(login) == LOGIN_MESSAGE
    assert download_reason("ERROR: [x] Private video: <urlopen error timed out>") == REMOVED_MESSAGE


def test_download_reason_ignores_the_extractor_and_id_prefix_of_each_line():
    for word in ("login", "private-video", "removed", "sign-in", "unable-to-extract", "timed-out"):
        assert download_reason(f"ERROR: [youtube] abc{word}xyz: the network dropped") == FAILED_MESSAGE, word
        assert download_reason(f"[youtube:tab] {word}: the network dropped") == FAILED_MESSAGE, word
    # only the id goes: the message after it still counts, and a line with no id keeps all of its words
    assert download_reason("ERROR: [youtube] abcloginxyz: Private video") == REMOVED_MESSAGE
    assert download_reason("ERROR: [generic] Unsupported URL: x\nERROR: [generic] Sign in") == LOGIN_MESSAGE
    assert download_reason("ERROR: Sign in to confirm") == LOGIN_MESSAGE
    # the same id on a warning line, with no ERROR line anywhere
    assert download_reason("WARNING: [youtube] abcloginxyz: nothing to see") == FAILED_MESSAGE


@pytest.mark.parametrize("stderr", [
    "", "   \n", "something odd", "ERROR: [youtube] abc123: the network dropped",
    "ERROR: [youtube] abc123: This video is not available from your location due to geo restriction",
    "ERROR: [generic] Unsupported URL: https://example.org/private-video-removed-sign-in",
    # a warning's words do not count; only the error line does
    "WARNING: [TikTok] 7696244076152229151: TikTok is requiring login for access to this content. "
    + COOKIES_HINT + "\nERROR: [TikTok] 7696244076152229151: the network dropped",
    "WARNING: [Instagram] No CSRF token set by Instagram API\nERROR: [Instagram] DRk3xYzAbCd: it broke",
])
def test_download_reason_unknown_is_general(stderr):
    assert download_reason(stderr) == FAILED_MESSAGE


def test_download_reason_order_private_before_login_before_site_changed():
    private_and_login = "ERROR: [youtube] a: Private video. Sign in if you've been granted access" + BUG_REPORT
    assert download_reason(private_and_login) == REMOVED_MESSAGE
    login_and_site = "ERROR: [youtube] a: Sign in to confirm you're not a bot. Unable to extract player" + BUG_REPORT
    assert download_reason(login_and_site) == LOGIN_MESSAGE
    network_and_site = "ERROR: [youtube] a: Unable to download webpage: <urlopen error timed out>" + BUG_REPORT
    assert download_reason(network_and_site) == FAILED_MESSAGE  # being offline is not "the site changed"


def test_download_reason_reads_the_error_lines_and_the_whole_text_when_there_are_none():
    # With an ERROR line, a warning's login words are ignored; without one, the whole text is read
    both = "WARNING: [x] Log in for access\nERROR: [x] Private video"
    assert download_reason(both) == REMOVED_MESSAGE
    assert download_reason("WARNING: [x] Log in for access") == LOGIN_MESSAGE


def test_download_reason_never_returns_the_raw_text():
    secret = "token=abc-secret-123"
    for stderr in (f"ERROR: [x] {secret} Private video", f"ERROR: [x] {secret} Sign in", f"ERROR: [x] {secret}",
                   f"ERROR: [x] Unable to extract {secret}", secret):
        reason = download_reason(stderr)
        assert reason in {FAILED_MESSAGE, REMOVED_MESSAGE, LOGIN_MESSAGE, SITE_CHANGED_MESSAGE}
        assert secret not in reason


def test_download_reason_ignores_the_pasted_link_inside_the_text():
    # the link comes from a stranger: "removed" or "login" inside it must not pick a reason
    stderr = "ERROR: [generic] Unsupported URL: https://example.org/video-has-been-removed?next=login&x=sign in"
    assert download_reason(stderr) == FAILED_MESSAGE


def test_download_reason_is_quick_on_large_text():
    started = time.perf_counter()
    assert download_reason("ERROR: [x] " + "a" * 2_000_000) == FAILED_MESSAGE
    assert download_reason("\n".join("WARNING: [x] noise " * 20 for _ in range(5_000))) == FAILED_MESSAGE
    for line in ("ERROR: [" + "a" * 2_000_000, "ERROR:" + " " * 2_000_000 + "[", "ERROR: [x] " + "a:" * 1_000_000,
                 "ERROR: [x] " + "a" * 2_000_000 + ":", "[" * 500_000 + "ERROR: [x] a", "ERROR: [x] Unable to download "
                 + "a" * 2_000_000):
        assert download_reason(line) == FAILED_MESSAGE
    assert time.perf_counter() - started < 3.0


def test_the_failure_reason_comes_from_yt_dlps_error_text(tools, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", "ERROR: [youtube] abc123: Private video. Sign in if you've been granted access")
    assert failure(fetch_info, tools, URL) == ("download", REMOVED)
    monkeypatch.setenv("FAKE_YTDLP_STDERR", "ERROR: [Instagram] a: You need to log in to access this content")
    assert failure(fetch_info, tools, URL) == ("download", LOGIN)
    monkeypatch.setenv("FAKE_YTDLP_STDERR", "ERROR: [TikTok] a: Unable to extract aweme detail info" + BUG_REPORT)
    assert failure(fetch_info, tools, URL) == ("download", SITE_CHANGED)
    monkeypatch.setenv("FAKE_YTDLP_STDERR", "")
    assert failure(fetch_info, tools, URL) == ("download", FAILED)


def test_a_failed_download_gives_the_reason_from_its_stderr_file(tools, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    for stderr, expected in [
        ("ERROR: [youtube] abc123: Private video. Sign in if you've been granted access to this video. "
         + COOKIES_HINT, REMOVED),
        ("ERROR: [youtube] abc123: Video unavailable. This video has been removed by the uploader", REMOVED),
        ("ERROR: [Instagram] a: You need to log in to access this content. " + COOKIES_HINT, LOGIN),
        ("ERROR: [TikTok] a: Unable to extract aweme detail info" + BUG_REPORT, SITE_CHANGED),
        ("ERROR: [youtube] abcloginxyz: Unable to extract player response" + BUG_REPORT, SITE_CHANGED),
        (OFFLINE, FAILED),
        ("", FAILED),
    ]:
        monkeypatch.setenv("FAKE_YTDLP_STDERR", stderr)
        run_dir = tmp_path / f"run{len(stderr)}"
        assert failure(download, tools, URL, run_dir, INFO) == ("download", expected), stderr


def test_a_failed_download_without_a_readable_stderr_file_is_the_general_failure(tools, tmp_path, monkeypatch):
    def nothing_written(on_line, alive):
        pass

    # the runner is replaced, so no error file is made
    scripted(monkeypatch, nothing_written, result=proc.WatchedResult(1, False, False))
    assert failure(download, tools, URL, tmp_path, INFO) == ("download", FAILED)
    assert not (tmp_path / "ytdlp-download.err").exists()


def test_a_failed_download_whose_stderr_file_cannot_be_read_is_the_general_failure(tools, tmp_path, monkeypatch):
    def a_folder_in_the_files_place(on_line, alive):
        (tmp_path / "ytdlp-download.err").mkdir()  # reading a folder as a file fails

    scripted(monkeypatch, a_folder_in_the_files_place, result=proc.WatchedResult(1, False, False))
    assert failure(download, tools, URL, tmp_path, INFO) == ("download", FAILED)


def test_a_failed_download_reads_only_the_tail_of_a_big_stderr_file_and_any_bytes(tools, tmp_path, monkeypatch):
    err = tmp_path / "ytdlp-download.err"
    filler = b"WARNING: [youtube] x: retrying\n" * 5_000  # about 155 KB, more than the 64 KiB that is read
    # the reason is on the last lines: it is found, and the garbage bytes before it do not stop the read
    scripted(monkeypatch, lambda on_line, alive: err.write_bytes(
        b"ERROR: [youtube] a: Private video\n" + filler + b"\xff\xfe\x80 ERROR: [x] a: Sign in to confirm\n"),
        result=proc.WatchedResult(1, False, False))
    assert failure(download, tools, URL, tmp_path, INFO) == ("download", LOGIN)
    # a reason only in the first part, beyond the tail, is not read
    scripted(monkeypatch, lambda on_line, alive: err.write_bytes(b"ERROR: [youtube] a: Private video\n" + filler),
             result=proc.WatchedResult(1, False, False))
    assert failure(download, tools, URL, tmp_path, INFO) == ("download", FAILED)


def test_the_stderr_tail_is_64_kib(tmp_path):
    err = tmp_path / "ytdlp-download.err"
    err.write_bytes(b"a" * 100_000 + b"b" * 65_536)
    assert download_module._stderr_tail(err) == "b" * 65_536
    err.write_bytes(b"short")
    assert download_module._stderr_tail(err) == "short"
    assert download_module._stderr_tail(tmp_path / "missing.err") == ""


@pytest.fixture
def sleeps():
    """A recording stand-in for the wait: nothing really sleeps."""
    waited: list[float] = []
    return waited


def flaky(monkeypatch, tmp_path, times: int, stderr: str) -> Path:
    """The fake fails its first ``times`` calls with ``stderr``; returns the file counting its calls."""
    counter = tmp_path / "count.txt"
    monkeypatch.setenv("FAKE_YTDLP_FAIL_TIMES", str(times))
    monkeypatch.setenv("FAKE_YTDLP_COUNTER", str(counter))
    monkeypatch.setenv("FAKE_YTDLP_STDERR", stderr)
    return counter


def test_5xx_retried_once_then_filed(tools, calls, tmp_path, monkeypatch, sleeps):
    counter = flaky(monkeypatch, tmp_path, 1, HTTP_503)
    info = fetch_info(tools, URL, sleeps.append)
    assert info == INFO
    assert sleeps == [5]
    assert len(calls()) == 2 and counter.read_text() == "2"
    assert calls()[0] == calls()[1] == metadata_command(tools, URL)[len(tools.ytdlp):]


def test_5xx_twice_fails(tools, calls, tmp_path, monkeypatch, sleeps):
    flaky(monkeypatch, tmp_path, 5, HTTP_503)
    assert failure(fetch_info, tools, URL, sleeps.append) == ("download", FAILED)
    assert sleeps == [5] and len(calls()) == 2  # one retry, never a third call


def test_5xx_second_answer_is_final_even_when_it_is_another_failure(tools, calls, tmp_path, monkeypatch, sleeps):
    # the first call fails with a 502, the second with a private video: that one is the answer
    counter = tmp_path / "count.txt"
    monkeypatch.setenv("FAKE_YTDLP_FAIL_TIMES", "9")
    monkeypatch.setenv("FAKE_YTDLP_COUNTER", str(counter))
    monkeypatch.setenv("FAKE_YTDLP_STDERR", "ERROR: [x] HTTP Error 502: Bad Gateway")
    outcomes = iter(["ERROR: [x] Private video"])

    def change_the_answer(seconds):
        sleeps.append(seconds)
        monkeypatch.setenv("FAKE_YTDLP_STDERR", next(outcomes))

    assert failure(fetch_info, tools, URL, change_the_answer) == ("download", REMOVED)
    assert sleeps == [5] and len(calls()) == 2


@pytest.mark.parametrize("stderr", [
    "ERROR: [x] HTTP Error 500: Internal Server Error", "error: [x] http error 504: gateway timeout",
])
def test_every_5xx_wording_is_retried_case_insensitively(tools, tmp_path, monkeypatch, sleeps, stderr):
    flaky(monkeypatch, tmp_path, 1, stderr)
    assert fetch_info(tools, URL, sleeps.append) == INFO
    assert sleeps == [5]


def test_4xx_not_retried(tools, calls, tmp_path, monkeypatch, sleeps):
    counter = flaky(monkeypatch, tmp_path, 1, HTTP_403)
    assert failure(fetch_info, tools, URL, sleeps.append) == ("download", FAILED)
    assert sleeps == [] and len(calls()) == 1 and counter.read_text() == "1"


@pytest.mark.parametrize("stderr", [
    "ERROR: [x] HTTP Error 404: Not Found", "ERROR: [x] HTTP Error 429: Too Many Requests",
    "ERROR: [x] Private video", "", "ERROR: [x] HTTP Error 5xx", "ERROR: [x] error 503 happened",
    "ERROR: [x] Service Unavailable 503",
])
def test_other_failures_are_not_retried(tools, calls, tmp_path, monkeypatch, sleeps, stderr):
    flaky(monkeypatch, tmp_path, 1, stderr)
    with pytest.raises(StepFailed):
        fetch_info(tools, URL, sleeps.append)
    assert sleeps == [] and len(calls()) == 1


def test_a_missing_program_is_not_retried(tmp_path, sleeps):
    gone = Tools(ytdlp=[str(tmp_path / "nope.exe")], engine=[], engine_dir=tmp_path, ffprobe=[])
    assert failure(fetch_info, gone, URL, sleeps.append) == ("download", FAILED)
    assert sleeps == []


def test_a_success_is_not_retried(tools, calls, sleeps):
    assert fetch_info(tools, URL, sleeps.append) == INFO
    assert sleeps == [] and len(calls()) == 1


def test_a_live_stream_after_a_retry_is_still_refused(tools, tmp_path, monkeypatch, sleeps):
    flaky(monkeypatch, tmp_path, 1, HTTP_503)
    monkeypatch.setenv("FAKE_YTDLP_MODE", "live")
    assert failure(fetch_info, tools, URL, sleeps.append) == ("download", LIVE)
    assert sleeps == [5]


def test_the_default_wait_is_the_real_sleep():
    assert fetch_info.__defaults__ == (time.sleep,)


# -- X: written posts, and sites with no video ---------------------------------------------------------------

NO_VIDEO = "No video in this post; only X's written posts are saved as text."
X_URL = "https://x.com/pennyfield/status/1234567890123"
# The two sentences, as yt-dlp 2026.10.26 prints them (twitter.py line 1377, instagram.py line 530)
TWEET_NO_VIDEO = "ERROR: [twitter] 1234567890123: No video could be found in this tweet"
INSTAGRAM_NO_VIDEO = "ERROR: [Instagram] DRk3xYzAbCd: There is no video in this post"
FACEBOOK_CANNOT_PARSE = "ERROR: [facebook] 123: Cannot parse data" + BUG_REPORT


def test_no_video_message_is_the_frozen_words():
    assert NO_VIDEO_MESSAGE == NO_VIDEO


@pytest.mark.parametrize("key, platform", [
    ("Twitter", "x"), ("TwitterBroadcast", "x"), ("TwitterSpaces", "x"), ("twitter", "x"), ("TWITTERCARD", "x"),
    ("TikTok", "tiktok"), ("Facebook", "facebook"), ("Instagram", "instagram"), ("Youtube", "youtube"),
    ("XHamster", "other"), ("Vimeo", "other"), ("", "other"), ("MyTwitter", "other"),
])
def test_platform_x_for_twitter_extractors(key, platform):
    assert platform_for(key) == platform


def test_parse_metadata_gives_platform_x_for_a_twitter_post():
    info = parse_metadata(json.dumps({"id": "1234567890123", "extractor_key": "Twitter", "title": "pennyfield - words"}))
    assert info.platform == "x"


@pytest.mark.parametrize("stderr", [
    TWEET_NO_VIDEO,
    TWEET_NO_VIDEO + BUG_REPORT,
    INSTAGRAM_NO_VIDEO,
    "ERROR: [twitter] 1234567890123: no video could be found in this tweet",
    "WARNING: [twitter] 1234567890123: something\nERROR: [twitter] 1234567890123: No video could be found in this tweet",
    "No video could be found in this tweet",
])
def test_a_post_with_no_video_gets_the_no_video_reason(stderr):
    assert download_reason(stderr) == NO_VIDEO_MESSAGE


def test_instagram_no_video_message(tools, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", INSTAGRAM_NO_VIDEO)
    assert failure(fetch_info, tools, "https://www.instagram.com/p/DRk3xYzAbCd/") == ("download", NO_VIDEO)
    assert download_reason(INSTAGRAM_NO_VIDEO) == NO_VIDEO_MESSAGE != SITE_CHANGED_MESSAGE


def test_facebook_cannot_parse_stays_site_changed(tools, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", FACEBOOK_CANNOT_PARSE)
    assert failure(fetch_info, tools, "https://www.facebook.com/someone/posts/123") == ("download", SITE_CHANGED)
    assert download_reason(FACEBOOK_CANNOT_PARSE) == SITE_CHANGED_MESSAGE


def test_fetch_info_raises_no_video_for_a_post_with_no_video(tools, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", TWEET_NO_VIDEO)
    with pytest.raises(NoVideo) as raised:
        fetch_info(tools, X_URL)
    assert (raised.value.step, raised.value.message) == ("download", NO_VIDEO)
    assert isinstance(raised.value, StepFailed)  # so a caller that knows nothing of it still reports a failure


def test_only_the_no_video_reason_raises_no_video(tools, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    for stderr, expected in [("ERROR: [twitter] 1234567890123: Requested tweet is unavailable", REMOVED),
                             ("ERROR: [twitter] 1234567890123: Could not retrieve guest token", SITE_CHANGED),
                             ("ERROR: [twitter] 1234567890123: NSFW tweet requires authentication", LOGIN),
                             (OFFLINE, FAILED), ("", FAILED), (FACEBOOK_CANNOT_PARSE, SITE_CHANGED)]:
        monkeypatch.setenv("FAKE_YTDLP_STDERR", stderr)
        with pytest.raises(StepFailed) as raised:
            fetch_info(tools, X_URL)
        assert not isinstance(raised.value, NoVideo), stderr
        assert raised.value.message == expected, stderr


def test_no_video_wins_over_the_network_and_site_changed_groups_and_loses_to_removed_and_login():
    assert download_reason(TWEET_NO_VIDEO + BUG_REPORT + " <urlopen error timed out>") == NO_VIDEO_MESSAGE
    assert download_reason("ERROR: [twitter] 1234567890123: Private video. " + TWEET_NO_VIDEO) == REMOVED_MESSAGE
    assert download_reason("ERROR: [twitter] 1234567890123: Sign in. " + TWEET_NO_VIDEO) == LOGIN_MESSAGE


def test_a_link_cannot_choose_the_no_video_reason():
    stderr = ("ERROR: [generic] Unsupported URL: https://example.org/no-video-could-be-found-in-this-tweet"
              "?there is no video in this post")
    assert download_reason(stderr) == FAILED_MESSAGE
    # the video id before the colon is not read either
    assert download_reason("ERROR: [twitter] thereisnovideointhispost: the network dropped") == FAILED_MESSAGE


ARTICLE_UNREADABLE = "This link leads to an X Article the app couldn't read. Open the link to read it on X."
ARTICLE_URL = "https://x.com/i/article/2127000000000000001"


@pytest.mark.parametrize("stderr", [
    f"ERROR: Unsupported URL: {ARTICLE_URL}",
    "ERROR: Unsupported URL: https://x.com/mu_author/article/2127000000000000001",
    "ERROR: [generic] Unsupported URL: http://twitter.com/i/article/2127000000000000001?s=20",
    f"WARNING: [generic] Falling back on generic information extractor\nERROR: Unsupported URL: {ARTICLE_URL}",
])
def test_an_article_address_in_yt_dlps_error_is_its_own_failure(tools, monkeypatch, stderr):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", stderr)
    with pytest.raises(LinksToArticle) as raised:
        fetch_info(tools, X_URL)
    assert (raised.value.step, raised.value.message) == ("details", ARTICLE_UNREADABLE)
    assert isinstance(raised.value, StepFailed)  # so a caller that knows nothing of it still reports a failure


@pytest.mark.parametrize("stderr", [
    "ERROR: Unsupported URL: https://example.org/i/article/2127000000000000001",
    "ERROR: Unsupported URL: https://x.com.evil.example/i/article/2127000000000000001",
    f"ERROR: Unsupported URL: https://example.org/?next={ARTICLE_URL}",
    "ERROR: Unsupported URL: https://x.com/mu_author/status/2127000000000000001",
    f"WARNING: Unsupported URL: {ARTICLE_URL}\nERROR: Unsupported URL: https://example.org/page",
    f"ERROR: [generic] {ARTICLE_URL}: Unable to download webpage: timed out",
    f"ERROR: [twitter] {ARTICLE_URL}: No video could be found in this tweet",
    f"ERROR: Private video. See {ARTICLE_URL}",
])
def test_only_an_unsupported_article_address_is_an_article(tools, monkeypatch, stderr):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", stderr)
    with pytest.raises(StepFailed) as raised:
        fetch_info(tools, X_URL)
    assert not isinstance(raised.value, LinksToArticle), stderr
    assert failure(fetch_info, tools, URL) == ("download", download_reason(stderr))  # the other reasons are what they were


# -- an X post that links to a web page ----------------------------------------------------------------------------

NOT_OPENED = ["--use-extractors", "default,-generic,end"]
UNSUPPORTED = "ERROR: Unsupported URL: https://example.org/page"
NO_FORMATS = "ERROR: [twitter] 1234567890123: No video formats found!" + BUG_REPORT


def x_post(card=None, media=None, quoted=None, wrapped=False, **legacy) -> str:
    """The page dump of a made-up post, with the name of its card and the kinds of its own and its quoted post's media."""
    changes = {}
    if card is not None:
        changes["card"] = {"rest_id": "card://1", "legacy": {"name": card, "url": "https://t.co/MU1"}}
    if quoted is not None:
        inner = {"rest_id": "999", "legacy": {"extended_entities": {"media": [{"type": quoted}]}}}
        changes["quoted_status_result"] = {"result": {"tweet": inner} if wrapped else inner}
    if media is not None:
        legacy["extended_entities"] = {"media": [{"type": media}]}
    return dump(x_answer(None, legacy={"full_text": "MU words", **legacy}, **changes))


@pytest.mark.parametrize("build", [
    lambda tools, tmp, url: metadata_command(tools, url),
    lambda tools, tmp, url: download_command(tools, url, tmp, INFO),
    lambda tools, tmp, url: post_pages_command(tools, url),
])
def test_only_an_x_posts_calls_leave_ordinary_pages_unopened(tools, tmp_path, build):
    for url in (X_URL, X_URL + "?s=20", "https://twitter.com/i/web/status/1234567890123"):
        command = build(tools, tmp_path, url)
        assert has_flag(command[:command.index("--")], NOT_OPENED), url
        assert command[-2:] == ["--", url]
    for url in (URL, "https://example.org/page", "https://x.com/i/broadcasts/1yNGaQLWpejGj", "https://t.co/AbCdEf1234"):
        assert "--use-extractors" not in build(tools, tmp_path, url), url


@pytest.mark.parametrize("stderr", [
    UNSUPPORTED,
    "WARNING: [twitter] something passing\n" + UNSUPPORTED,
    "ERROR: Unsupported URL: https://www.youtube.com/about",
    "ERROR: [bbc] technology: Unable to extract playlist data" + BUG_REPORT,
    "ERROR: [DRM] The requested site is known to use DRM protection. It will NOT be supported.\n       Please DO NOT open",
    "ERROR: [vimeo] 123: This video is private. Sign in",
    "ERROR: [twitter:shortener] MU1: Unable to download webpage: HTTP Error 403: Forbidden",
    "ERROR: [twitter:shortener] MU1: Unable to download webpage: HTTP Error 404: Not Found",
    "ERROR: [instagram:user] mu: Unable to extract data" + BUG_REPORT,
    "ERROR: Unsupported URL: https://www.facebook.com/mu",
    "ERROR: Unsupported URL: https://example.org/fb.watch/MU1",
])
def test_a_failure_of_the_page_an_x_post_links_to_leaves_the_posts_words(tools, calls, monkeypatch, stderr):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", stderr)
    with pytest.raises(NoVideo):
        fetch_info(tools, X_URL)
    # yt-dlp's own words are enough and X is not asked again, unless its short address hides where the link leads
    assert len(calls()) == (2 if "shortener" in stderr else 1)
    with pytest.raises(StepFailed) as raised:  # any other link fails for the reason it always did
        fetch_info(tools, "https://example.org/page")
    assert not isinstance(raised.value, NoVideo) and raised.value.message == download_reason(stderr)


@pytest.mark.parametrize("stderr", [
    "ERROR: [youtube] abc123: Private video. Sign in if you've been granted access to this video",
    "ERROR: [youtube:tab] abc: Unable to download API page: timed out",
    "ERROR: [TikTok] 1: Video not available, status code 10204",
    "ERROR: [vm.tiktok] MU1: Unable to download webpage: timed out",
    "ERROR: [facebook:reel] 1: Cannot parse data",
    "ERROR: [Instagram] 1: You need to log in to access this content",
    "ERROR: [twitter] 1234567890123: Unable to download JSON metadata: timed out",
    "ERROR: [twitter:broadcast] 1: Broadcast no longer exists",
    "ERROR: something with no site",
    "WARNING: Unsupported URL: https://example.org/page\nERROR: [twitter] 1: Account suspended",
    UNSUPPORTED + "\nERROR: [twitter] 1: Account suspended",
    "Unsupported URL: https://example.org/page",
    "",
])
def test_a_failure_of_x_or_of_a_linked_video_is_still_a_failure(tools, monkeypatch, stderr):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", stderr)
    with pytest.raises(StepFailed) as raised:
        fetch_info(tools, X_URL)
    assert not isinstance(raised.value, NoVideo)
    assert raised.value.message == download_reason(stderr)


@pytest.mark.parametrize("answer", [
    x_post("summary_large_image"), x_post("3691233323:summary_large_image"), x_post("summary_large_image", "photo"),
    x_post("summary_large_image", quoted="photo"),
])
def test_a_post_with_a_large_link_preview_and_no_video_leaves_its_words(tools, calls, monkeypatch, answer):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", NO_FORMATS)
    monkeypatch.setenv("FAKE_YTDLP_PAGES", answer)
    with pytest.raises(NoVideo):
        fetch_info(tools, X_URL)
    assert ["--dump-pages" in call for call in calls()] == [False, True]


def linking(address, card="summary_large_image", **more) -> str:
    """The dump of a post with two links, the second one the preview's, as X ties them together: by the short address."""
    urls = [{"url": "https://t.co/MU0", "expanded_url": "https://youtu.be/another"},
            {"url": "https://t.co/MU1", "expanded_url": address}]
    return x_post(card, entities={"urls": urls}, **more)


@pytest.mark.parametrize("address", [
    "https://youtu.be/abc123", "https://www.youtube.com/watch?v=abc123", "http://www.tiktok.com/@mu/video/1",
    "https://www.facebook.com/reel/1", "https://www.instagram.com/reel/MU/",
])
def test_a_large_preview_of_a_video_sites_link_gives_that_video(tools, calls, monkeypatch, address):
    monkeypatch.setenv("FAKE_YTDLP_FAIL_FOR", "x.com/")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", NO_FORMATS)
    monkeypatch.setenv("FAKE_YTDLP_PAGES", linking(address))
    info = fetch_info(tools, X_URL)
    assert (info.platform, info.video_id, info.found_at) == ("youtube", "abc123", address)  # the fake's one video
    assert [call[-1] for call in calls()] == [X_URL, X_URL, address]
    assert has_flag(calls()[2], NOT_OPENED)  # an ordinary page of that site gives no video either


@pytest.mark.parametrize("address", [
    "https://example.org/page", "https://youtube.com.evil.example/watch?v=1", "https://x.com/mu/status/2", "youtu.be/abc123",
    "ftp://youtu.be/abc123", "--exec youtu.be", "https://[youtu.be", "", None, 5,
])
def test_a_large_preview_of_any_other_link_leaves_the_words(tools, calls, monkeypatch, address):
    monkeypatch.setenv("FAKE_YTDLP_FAIL_FOR", "x.com/")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", NO_FORMATS)
    monkeypatch.setenv("FAKE_YTDLP_PAGES", linking(address))
    with pytest.raises(NoVideo):
        fetch_info(tools, X_URL)
    assert [call[-1] for call in calls()] == [X_URL, X_URL]  # that page is never opened


@pytest.mark.parametrize("address", [
    "https://fb.watch/MU1/", "https://www.facebook.com/share/v/MU1/", "https://www.facebook.com/share/r/MU1/",
    "https://www.instagram.com/share/reel/MU1",
])
def test_a_share_address_only_the_generic_reader_follows_is_asked_for_by_itself(tools, calls, monkeypatch, address):
    monkeypatch.setenv("FAKE_YTDLP_FAIL_FOR", "x.com/")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", f"ERROR: Unsupported URL: {address}")
    assert fetch_info(tools, X_URL).found_at == address
    assert [call[-1] for call in calls()] == [X_URL, address] and "--use-extractors" not in calls()[1]
    monkeypatch.setenv("FAKE_YTDLP_FAIL_FOR", "http")  # and when it fails too, that failure is shown
    with pytest.raises(StepFailed) as raised:
        fetch_info(tools, X_URL)
    assert not isinstance(raised.value, NoVideo) and raised.value.message == FAILED


SHORTENER = "ERROR: [twitter:shortener] MU1: Unable to download webpage: HTTP Error 429: Too Many Requests"


def test_a_refused_short_address_of_a_video_is_asked_for_by_its_own(tools, calls, monkeypatch):
    address = "https://www.tiktok.com/@mu/video/1"
    monkeypatch.setenv("FAKE_YTDLP_FAIL_FOR", "x.com/")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", SHORTENER)
    monkeypatch.setenv("FAKE_YTDLP_PAGES", linking(address, "summary"))
    assert fetch_info(tools, X_URL).found_at == address
    monkeypatch.setenv("FAKE_YTDLP_PAGES", linking("https://example.org/page", "summary"))
    with pytest.raises(NoVideo):
        fetch_info(tools, X_URL)
    assert [call[-1] for call in calls()] == [X_URL, X_URL, address, X_URL, X_URL]


def test_a_large_preview_of_a_page_on_a_video_site_leaves_the_words(tools, monkeypatch):
    page = "https://www.facebook.com/mu"
    for said in (f"ERROR: Unsupported URL: {page}", "ERROR: [generic] mu: Unable to download webpage: HTTP Error 400"):
        replies = {X_URL: NO_FORMATS, page: said}

        def fake(cmd, replies=replies, **options):
            return proc.Result(1, linking(page) if "--dump-pages" in cmd else "", replies[cmd[-1]])

        monkeypatch.setattr(download_module, "run", fake)
        with pytest.raises(NoVideo):
            fetch_info(tools, X_URL)


def test_a_long_posts_large_preview_is_found_among_its_own_links(tools, monkeypatch):
    urls = [{"url": "https://t.co/MU1", "expanded_url": "https://youtu.be/abc123"}]
    answer = x_answer("MU a long text", card={"legacy": {"name": "summary_large_image", "url": "https://t.co/MU1"}})
    answer["data"]["tweetResult"]["result"]["note_tweet"]["note_tweet_results"]["result"]["entity_set"] = {"urls": urls}
    monkeypatch.setenv("FAKE_YTDLP_FAIL_FOR", "x.com/")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", NO_FORMATS)
    monkeypatch.setenv("FAKE_YTDLP_PAGES", dump(answer))
    assert fetch_info(tools, X_URL).found_at == "https://youtu.be/abc123"


@pytest.mark.parametrize("urls", [None, "strange", [None, "strange", {}], [{"url": "https://t.co/MU2", "expanded_url": URL}]])
def test_a_large_preview_whose_link_is_not_known_leaves_the_words(tools, monkeypatch, urls):
    monkeypatch.setenv("FAKE_YTDLP_FAIL_FOR", "x.com/")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", NO_FORMATS)
    monkeypatch.setenv("FAKE_YTDLP_PAGES", x_post("summary_large_image", entities={"urls": urls}))
    with pytest.raises(NoVideo):
        fetch_info(tools, X_URL)


def test_a_large_preview_of_a_video_that_fails_shows_that_failure(tools, monkeypatch):
    replies = {X_URL: NO_FORMATS, "https://youtu.be/abc123": "ERROR: [youtube] abc123: Private video"}

    def fake(cmd, **options):
        return proc.Result(1, linking("https://youtu.be/abc123") if "--dump-pages" in cmd else "", replies[cmd[-1]])

    monkeypatch.setattr(download_module, "run", fake)
    with pytest.raises(StepFailed) as raised:
        fetch_info(tools, X_URL)
    assert not isinstance(raised.value, NoVideo) and raised.value.message == REMOVED


def test_a_video_found_at_the_link_itself_names_no_other_address(tools):
    assert fetch_info(tools, X_URL).found_at == "" and fetch_info(tools, URL).found_at == ""


@pytest.mark.parametrize("answer", [
    "", x_post(), x_post("amplify"), linking("https://youtu.be/abc123", "amplify"),
    linking("https://youtu.be/abc123", media="video"), x_post("player"), x_post("summary_large_image", "video"),
    x_post("summary_large_image", "animated_gif"), x_post("summary_large_image", quoted="video"),
    x_post("summary_large_image", quoted="video", wrapped=True),
    x_post("summary_large_image", extended_entities="strange"), x_post("summary_large_image", "video", quoted="photo"),
    dump(x_answer(None, sid="999", card={"legacy": {"name": "summary_large_image"}})),
])
def test_a_video_x_gives_no_formats_for_is_still_a_failure(tools, monkeypatch, answer):
    """The post has a video of its own, or X's answer does not tell: its words alone would hide that."""
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", NO_FORMATS)
    monkeypatch.setenv("FAKE_YTDLP_PAGES", answer)
    with pytest.raises(StepFailed) as raised:
        fetch_info(tools, X_URL)
    assert not isinstance(raised.value, NoVideo) and raised.value.message == SITE_CHANGED


def test_the_download_call_keeps_a_plain_step_failed_for_the_no_video_words(tools, tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", TWEET_NO_VIDEO)
    with pytest.raises(StepFailed) as raised:
        download(tools, X_URL, tmp_path, INFO)
    assert not isinstance(raised.value, NoVideo) and raised.value.message == NO_VIDEO


# -- the page dump of an X post (a long post's whole words) --------------------------------------------------------

def test_post_pages_command_is_controlled_and_downloads_nothing(tools):
    command = post_pages_command(tools, X_URL)
    assert command[:2] == tools.ytdlp and command[-2:] == ["--", X_URL]
    text = "\0".join(command)
    for flags in GLOBAL_FLAGS:
        assert "\0".join(flags) in text
    assert {"--skip-download", "--dump-pages", "--no-quiet"} <= set(command)
    assert not {"-j", "-x", "-o", "--print", "--write-pages"} & set(command)  # nothing is written to a file


def test_post_pages_gives_the_dump_even_when_yt_dlp_ends_in_no_video(tools, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_PAGES", "MU a dump")
    assert post_pages(tools, X_URL).strip() == "MU a dump"
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", "ERROR: [twitter] 1: No video could be found in this tweet")
    assert post_pages(tools, X_URL).strip() == "MU a dump"


def test_post_pages_has_a_time_limit_and_starts_in_the_apps_folder(tools, tmp_path, monkeypatch):
    tools = replace(tools, home=tmp_path / "home")
    seen: list = []

    def fake(cmd, env=None, cwd=None, input_text=None, timeout=None):
        seen.append((cwd, timeout))
        return proc.Result(-1, "MU half a dump", "", timed_out=True)

    monkeypatch.setattr(download_module, "run", fake)
    assert post_pages(tools, X_URL) == ""  # a stuck call gives nothing
    assert seen == [(tmp_path / "home", 60)]


def test_post_pages_gives_nothing_when_yt_dlp_cannot_start(tools, tmp_path):
    assert post_pages(replace(tools, ytdlp=[str(tmp_path / "no-such.exe")]), X_URL) == ""
