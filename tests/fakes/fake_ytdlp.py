"""Stands in for yt-dlp. What it does comes from the environment, so one script covers every case.

FAKE_YTDLP_LOG          a file; each call appends its arguments as one JSON line
FAKE_YTDLP_MODE         ok (default) | fail (exit 1) | live (a live video: no output, exit 0)
                        | path (a download that prints FAKE_YTDLP_PATH instead of its own file)
FAKE_YTDLP_JSON         the metadata line to print (a default one otherwise)
FAKE_YTDLP_UPDATE_EXIT  the exit code of -U (default 0)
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
    if mode == "fail":
        return 1
    if mode == "live":
        return 0
    if "-j" in argv:
        print(os.environ.get("FAKE_YTDLP_JSON") or json.dumps(DEFAULT_JSON))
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
