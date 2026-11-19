"""Stands in for FFprobe, which reports one length for any file.

FAKE_FFPROBE_OUT     the text it prints as the length in seconds (default 84.4: the length of the fake yt-dlp's
                     default video, so a download passes the worker's length check unless a test says otherwise)
FAKE_FFPROBE_EXIT    the exit code (default 0)
FAKE_FFPROBE_SLEEP   seconds to sleep before printing anything (default 0), for a probe that is stuck
FAKE_FFPROBE_STREAMS what the call with ``-select_streams`` (the worker's look at a file the person gave) prints as
                     the audio stream: default ``audio`` (``codec_type=audio``); ``none`` for a file with no audio
                     stream (an environment variable cannot be set to the empty text on Windows)
FAKE_FFPROBE_FORMAT  what that call prints as the file's ``format_name`` (default the mp4 family's)
FAKE_FFPROBE_LOG     a file; each call appends its arguments as one JSON line

The call with ``-select_streams`` prints ``codec_type=...`` (unless ``none``), ``format_name=...`` and
``duration=<FAKE_FFPROBE_OUT>`` in FFprobe's ``default`` shape; every other call prints just the length.
"""

import json
import os
import sys
import time

if __name__ == "__main__":
    log = os.environ.get("FAKE_FFPROBE_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(sys.argv[1:]) + "\n")
    time.sleep(float(os.environ.get("FAKE_FFPROBE_SLEEP", "0")))
    length = os.environ.get("FAKE_FFPROBE_OUT", "84.4")
    if "-select_streams" in sys.argv:
        streams = os.environ.get("FAKE_FFPROBE_STREAMS", "audio")
        if streams != "none":
            print(f"codec_type={streams}")
        print("format_name=" + os.environ.get("FAKE_FFPROBE_FORMAT", "mov,mp4,m4a,3gp,3g2,mj2"))
        print(f"duration={length}")
    else:
        print(length)
    sys.exit(int(os.environ.get("FAKE_FFPROBE_EXIT", "0")))
