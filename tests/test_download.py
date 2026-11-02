"""The yt-dlp and FFprobe calls: command shapes, reading the metadata, the downloader.

yt-dlp's output comes from a program acting on strangers' pages, so the tests feed the
readers wrong shapes and the downloader paths that point outside the run folder.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from study_transcriber.download import (
    StepFailed, VideoInfo, download, download_command, fetch_info, inside_run_dir, metadata_command,
    parse_metadata, platform_for, probe_duration, update_command, update_ytdlp,
)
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
DOWNLOAD_FLAGS = [["-f", "ba/b"], ["-x"], ["--audio-format", "mp3"], ["--restrict-filenames"], ["--no-progress"]]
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
