"""Stands in for the engine helper (``engine_helper.py``). What it does comes from the environment, so one script
covers every case of the tool's transcribe step. It is run as ``fake_engine.py <audio> <out dir> <word list>``.

FAKE_ENGINE_MODE    ok (default)  prints a few progress lines and writes ``captions.srt`` (the same two cues the
                                  Buzz fake used to write), exit 0
                    silence       writes an empty ``captions.srt``, exit 0 (no speech)
                    exit30 | exit31 | exit7    exit with that number, writing nothing
                    stall         prints one progress line, then sleeps a minute
                    silent        prints nothing at all and sleeps a minute
                    rubbish       prints lines that are not progress for ever (20 s at most, then exit 9)
                    repeat        prints the same ``at`` for ever (20 s at most, then exit 9)
                    orphan        starts a program that keeps stdout open for a minute (its pid goes to the file
                                  named by FAKE_ENGINE_PIDFILE), then exits 0 at once: like ``orphan`` in ``fake_stall.py``
                    nocaptions    exit 0 and no file
                    text          ``captions.srt`` holds FAKE_ENGINE_SRT, exit 0
                    badbytes      ``captions.srt`` is not UTF-8, exit 0
                    shapes        prints the lines of FAKE_ENGINE_LINES (JSON list of strings), then ``ok``
                    between       leaves ``subtitles.srt`` (see FAKE_ENGINE_SHORT_FILE) and ``captions.srt.part`` and exits
                                  1: a run stopped between the helper's two renames
FAKE_ENGINE_SHORT_FILE  a file; its bytes are written as ``subtitles.srt`` (before ``captions.srt``) in every mode that
                    writes captions; unset, no ``subtitles.srt`` is written (the helper's short lines failed or are off)
FAKE_ENGINE_RECORD  a file; each call appends one JSON line: its arguments, working folder, the values of
                    HF_HUB_OFFLINE, ORT_DISABLE_TELEMETRY, BUZZ_DISABLE_TELEMETRY and TRANSCRIPT_SHELF_DEVICE (null
                    when not set) and the first entry of PATH
FAKE_ENGINE_STARTED a file; created when the engine starts working (so a test knows it is running)
FAKE_ENGINE_WAIT_FOR a file; the engine waits (up to 30 s) until it exists before it writes its captions
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_SRT = (
    "1\n00:00:00,000 --> 00:00:04,000\nHello and welcome.\n\n"
    "2\n00:00:04,000 --> 00:00:09,500\nToday we use Claude Code\nto build a small tool.\n"
)
_MINUTE = 60
_FOR_EVER = 20  # seconds: how long "for ever" lasts in the modes that print without end


def _record(argv: list[str]) -> None:
    log = os.environ.get("FAKE_ENGINE_RECORD")
    if not log:
        return
    row = {"argv": argv, "cwd": os.getcwd(), "path_first": os.environ.get("PATH", "").split(os.pathsep)[0]}
    for name in ("HF_HUB_OFFLINE", "ORT_DISABLE_TELEMETRY", "BUZZ_DISABLE_TELEMETRY", "TRANSCRIPT_SHELF_DEVICE"):
        row[name] = os.environ.get(name)
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")


def _write_short(out_dir: Path) -> None:
    """The helper's second file, ``subtitles.srt``: the bytes of the file FAKE_ENGINE_SHORT_FILE names, when it is set."""
    source = os.environ.get("FAKE_ENGINE_SHORT_FILE")
    if source:
        (out_dir / "subtitles.srt").write_bytes(Path(source).read_bytes())


def _progress(at: float, of: float) -> None:
    print(json.dumps({"at": at, "of": of}), flush=True)


def main(argv: list[str]) -> int:
    _record(argv)
    audio, out_dir = argv[0], Path(argv[1])
    mode = os.environ.get("FAKE_ENGINE_MODE", "ok")
    started, wait_for = os.environ.get("FAKE_ENGINE_STARTED"), os.environ.get("FAKE_ENGINE_WAIT_FOR")
    if started:
        Path(started).write_text("started")
    if wait_for:
        deadline = time.monotonic() + 30
        while not Path(wait_for).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
    if mode in ("exit30", "exit31", "exit7"):
        return int(mode.removeprefix("exit"))
    if mode == "stall":
        _progress(1.0, 10.0)
        time.sleep(_MINUTE)
        return 0
    if mode == "silent":
        time.sleep(_MINUTE)
        return 0
    if mode == "rubbish":  # for ever, but at most 20 s, so a runner that never stops it fails a test instead of hanging it
        number, end = 0, time.monotonic() + _FOR_EVER
        while time.monotonic() < end:
            number += 1
            print(f"rubbish {number} " + "#" * 50, flush=True)
            time.sleep(0.003)
        return 9
    if mode == "repeat":
        end = time.monotonic() + _FOR_EVER
        while time.monotonic() < end:
            _progress(5.0, 10.0)
            time.sleep(0.003)
        return 9
    if mode == "orphan":
        child = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({_MINUTE})"],
                                 stdout=sys.stdout, stderr=sys.stderr)
        Path(os.environ["FAKE_ENGINE_PIDFILE"]).write_text(str(child.pid), encoding="utf-8")
        return 0
    if mode == "nocaptions":
        return 0
    if mode == "between":  # stopped between the helper's two renames: subtitles.srt is there, captions.srt is still a .part
        out_dir.mkdir(parents=True, exist_ok=True)
        _write_short(out_dir)
        (out_dir / "captions.srt.part").write_bytes(DEFAULT_SRT.encode("utf-8"))
        return 1
    if mode == "shapes":
        for line in json.loads(os.environ["FAKE_ENGINE_LINES"]):
            print(line, flush=True)
    elif mode == "ok":
        _progress(4.0, 9.5)
        _progress(9.5, 9.5)
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_short(out_dir)  # before captions.srt, as the real helper renames its two files
    target = out_dir / "captions.srt"
    if mode == "silence":
        target.write_bytes(b"")
    elif mode == "badbytes":
        target.write_bytes(b"1\n00:00:00,000 --> 00:00:01,000\nbad \xff byte\n")
    elif mode == "text":
        target.write_bytes(os.environ.get("FAKE_ENGINE_SRT", "").encode("utf-8"))
    else:
        target.write_bytes(DEFAULT_SRT.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
