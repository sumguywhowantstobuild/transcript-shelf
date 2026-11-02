"""Stands in for Buzz. What it does comes from the environment, so one script covers every case.

It reads the same arguments Buzz does (``-d <folder>`` and the audio file last) and writes the
captions the way Buzz names them: ``<audio stem> (transcribed on DD-Mon-YYYY HH-MM-SS).srt``,
UTF-8 with no byte-order mark.

FAKE_BUZZ_LOG    a file; each call appends one JSON line: its arguments and the value of
                 BUZZ_DISABLE_TELEMETRY in its environment
FAKE_BUZZ_MODE   ok (default) | fail (exit FAKE_BUZZ_EXIT, default 3, no file) | none (exit 0, no file)
                 | two (two files) | empty (an empty file) | badbytes (a file that is not UTF-8)
                 | text (the file holds FAKE_BUZZ_SRT)
FAKE_BUZZ_STARTED  a file; created when Buzz starts working (so a test knows Buzz is running)
FAKE_BUZZ_WAIT_FOR a file; Buzz waits (up to 30 s) until it exists before writing its captions
"""

import json
import os
import sys
import time
from pathlib import Path

DEFAULT_SRT = (
    "1\n00:00:00,000 --> 00:00:04,000\nHello and welcome.\n\n"
    "2\n00:00:04,000 --> 00:00:09,500\nToday we use Claude Code\nto build a small tool.\n"
)
NAME = "{stem} (transcribed on {stamp}).srt"


def main(argv: list[str]) -> int:
    log = os.environ.get("FAKE_BUZZ_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"argv": argv, "telemetry": os.environ.get("BUZZ_DISABLE_TELEMETRY")}) + "\n")
    mode = os.environ.get("FAKE_BUZZ_MODE", "ok")
    started, wait_for = os.environ.get("FAKE_BUZZ_STARTED"), os.environ.get("FAKE_BUZZ_WAIT_FOR")
    if started:
        Path(started).write_text("started")
    if wait_for:
        deadline = time.monotonic() + 30
        while not Path(wait_for).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
    if mode == "fail":
        return int(os.environ.get("FAKE_BUZZ_EXIT", "3"))
    if mode == "none":
        return 0
    folder = Path(argv[argv.index("-d") + 1])
    stem = Path(argv[-1]).stem
    folder.mkdir(parents=True, exist_ok=True)
    first = folder / NAME.format(stem=stem, stamp="01-Nov-2026 10-00-00")
    if mode == "empty":
        first.write_bytes(b"")
    elif mode == "badbytes":
        first.write_bytes(b"1\n00:00:00,000 --> 00:00:01,000\nbad \xff byte\n")
    elif mode == "text":
        first.write_bytes(os.environ.get("FAKE_BUZZ_SRT", "").encode("utf-8"))
    else:
        first.write_bytes(DEFAULT_SRT.encode("utf-8"))
    if mode == "two":
        (folder / NAME.format(stem=stem, stamp="01-Nov-2026 10-00-05")).write_bytes(DEFAULT_SRT.encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
