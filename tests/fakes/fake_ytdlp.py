"""Stands in for yt-dlp. What it does comes from the environment, so one script covers every case.

FAKE_YTDLP_LOG          a file; each call appends its arguments as one JSON line
FAKE_YTDLP_MODE         ok (default) | fail (exit 1) | live (a live video: no output, exit 0)
                        | path (a download that prints FAKE_YTDLP_PATH instead of its own file)
                        | stall (a download that prints its progress lines, then sleeps a minute)
                        | convert (a download that prints its progress lines, then makes its file grow in
                          steps before printing the path, as FFmpeg does: FAKE_YTDLP_CONVERT_STEPS steps,
                          default 15, FAKE_YTDLP_CONVERT_PAUSE seconds apart, default 0.1)
FAKE_YTDLP_PROGRESS     a download's progress lines, as a comma-separated list of byte counts; each is printed
                        as "[st-bytes] <count>" before the path, when the command asks for the progress
                        template (default: none)
FAKE_YTDLP_JSON        the metadata line to print (a default one otherwise)
FAKE_YTDLP_UPDATE_EXIT  the exit code of -U (default 0)
FAKE_YTDLP_FAIL_FOR     a text; a link containing it behaves as in ``fail`` mode, others as in FAKE_YTDLP_MODE
FAKE_YTDLP_LIVE_FOR     a text; a link containing it behaves as in ``live`` mode
FAKE_YTDLP_ID_FROM_URL  when set, the video id is the last part of the link (one fake, many videos)
"""

import json
import os
import sys
import time
from pathlib import Path

DEFAULT_JSON = {
    "id": "abc123",
    "extractor_key": "Youtube",
    "title": "A talk",
    "uploader": "A speaker",
    "duration": 84.4,
    "webpage_url": "https://www.youtube.com/watch?v=abc123",
    "is_live": False,
}


def main(argv: list[str]) -> int:
    log = os.environ.get("FAKE_YTDLP_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv) + "\n")
    mode = os.environ.get("FAKE_YTDLP_MODE", "ok")
    if "-U" in argv:
        return int(os.environ.get("FAKE_YTDLP_UPDATE_EXIT", "0"))
    url = argv[-1]
    if os.environ.get("FAKE_YTDLP_FAIL_FOR") and os.environ["FAKE_YTDLP_FAIL_FOR"] in url:
        mode = "fail"
    if os.environ.get("FAKE_YTDLP_LIVE_FOR") and os.environ["FAKE_YTDLP_LIVE_FOR"] in url:
        mode = "live"
    if mode == "fail":
        return 1
    if mode == "live":
        return 0
    if "-j" in argv:
        raw = os.environ.get("FAKE_YTDLP_JSON") or json.dumps(DEFAULT_JSON)
        if os.environ.get("FAKE_YTDLP_ID_FROM_URL"):
            raw = json.dumps({**json.loads(raw), "id": url.rstrip("/").rsplit("/", 1)[-1]})
        print(raw)  # printed as given: some tests feed it text that is not JSON
        return 0
    if "--progress-template" in argv:
        for count in filter(None, os.environ.get("FAKE_YTDLP_PROGRESS", "").split(",")):
            print(f"[st-bytes] {count}", flush=True)
    if mode == "stall":
        time.sleep(60)
        return 0
    if mode == "path":
        print(os.environ.get("FAKE_YTDLP_PATH", ""))
        return 0
    template = argv[argv.index("-o") + 1].replace("%(ext)s", "mp3").replace("%%", "%")
    target = Path(template)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"audio")
    if mode == "convert":
        with open(target, "ab") as handle:
            for _ in range(int(os.environ.get("FAKE_YTDLP_CONVERT_STEPS", "15"))):
                time.sleep(float(os.environ.get("FAKE_YTDLP_CONVERT_PAUSE", "0.1")))
                handle.write(b"more audio")
                handle.flush()
    print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
