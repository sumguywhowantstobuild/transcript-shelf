"""File-name pieces made from outside text."""

import re

_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
_MAX_ID_LENGTH = 64


def safe_id(video_id: str) -> str:
    """A video id as a file-name part: anything outside A-Z, a-z, 0-9, _ and - becomes _, cut to 64."""
    return _UNSAFE.sub("_", video_id)[:_MAX_ID_LENGTH]
