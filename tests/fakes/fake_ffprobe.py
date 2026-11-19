"""Stands in for FFprobe, which reports one length for any file.

FAKE_FFPROBE_OUT   the text it prints as the length in seconds (default 84.4: the length of the fake yt-dlp's
                   default video, so a download passes the worker's length check unless a test says otherwise)
FAKE_FFPROBE_EXIT  the exit code (default 0)
FAKE_FFPROBE_SLEEP seconds to sleep before printing anything (default 0), for a probe that is stuck
"""

import os
import sys
import time

if __name__ == "__main__":
    time.sleep(float(os.environ.get("FAKE_FFPROBE_SLEEP", "0")))
    print(os.environ.get("FAKE_FFPROBE_OUT", "84.4"))
    sys.exit(int(os.environ.get("FAKE_FFPROBE_EXIT", "0")))
