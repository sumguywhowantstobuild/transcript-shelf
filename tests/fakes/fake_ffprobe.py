"""Stands in for FFprobe: prints FAKE_FFPROBE_OUT and exits with FAKE_FFPROBE_EXIT (default 0)."""

import os
import sys

if __name__ == "__main__":
    print(os.environ.get("FAKE_FFPROBE_OUT", "64.9"))
    sys.exit(int(os.environ.get("FAKE_FFPROBE_EXIT", "0")))
