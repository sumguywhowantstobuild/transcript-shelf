"""Stands in for yt-dlp. What it does comes from the environment, so one script covers every case.

FAKE_YTDLP_LOG          a file; each call appends its arguments as one JSON line
FAKE_YTDLP_MODE         ok (default) | fail (exit 1) | live (a live video: no output, exit 0)
                        | path (a download that prints FAKE_YTDLP_PATH instead of its own file)
FAKE_YTDLP_JSON         the metadata line to print (a default one otherwise)
FAKE_YTDLP_UPDATE_EXIT  the exit code of -U (default 0)
FAKE_YTDLP_FAIL_FOR     a text; a link containing it behaves as in ``fail`` mode, others as in FAKE_YTDLP_MODE
FAKE_YTDLP_LIVE_FOR     a text; a link containing it behaves as in ``live`` mode
FAKE_YTDLP_ID_FROM_URL  when set, the video id is the last part of the link (one fake, many videos)
"""

import json
import os
import sys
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
    if mode == "path":
        print(os.environ.get("FAKE_YTDLP_PATH", ""))
        return 0
    template = argv[argv.index("-o") + 1].replace("%(ext)s", "mp3").replace("%%", "%")
    target = Path(template)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"audio")
    print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
