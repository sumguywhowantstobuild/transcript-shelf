"""Captions grouped into timed paragraphs, and how a time is written.

A new paragraph starts before a cue when the gap from the previous cue's end is 2 s or more, or when
the previous cue ended a sentence and 60 s have passed since the paragraph's start, or when this cue
would end more than 90 s after the paragraph's start. A paragraph's first cue is always kept whole,
and every word is kept, in order. Times are compared in whole milliseconds so that 12.3 - 10.3 counts
as the 2 seconds it is.
"""

from dataclasses import dataclass
from urllib.parse import quote

from study_transcriber.captions import Cue

_PAUSE_MS = 2000
_SENTENCE_MS = 60_000
_CAP_MS = 90_000
_SENTENCE_ENDS = (".", "?", "!", "…")


@dataclass(frozen=True)
class Paragraph:
    start: float  # seconds
    text: str


def group(cues: list[Cue]) -> list[Paragraph]:
    paragraphs: list[Paragraph] = []
    texts: list[str] = []
    start = 0.0
    previous: Cue | None = None
    for cue in cues:
        if previous is not None and _break_before(cue, previous, start):
            paragraphs.append(Paragraph(start, " ".join(texts)))
            texts = []
        if not texts:
            start = cue.start
        texts.append(cue.text)
        previous = cue
    if texts:
        paragraphs.append(Paragraph(start, " ".join(texts)))
    return paragraphs


def _break_before(cue: Cue, previous: Cue, start: float) -> bool:
    if _ms(cue.start - previous.end) >= _PAUSE_MS:
        return True
    if previous.text.rstrip().endswith(_SENTENCE_ENDS) and _ms(previous.end - start) >= _SENTENCE_MS:
        return True
    return _ms(cue.end - start) > _CAP_MS


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


def format_time(seconds: float) -> str:
    """``m:ss`` under an hour, ``h:mm:ss`` from an hour; whole seconds, rounded down."""
    whole = max(0, int(seconds))
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def youtube_time_link(video_id: str, seconds: float) -> str:
    """A link to the video at that second, built from the id (not from the pasted address)."""
    return f"https://www.youtube.com/watch?v={quote(video_id, safe='')}&t={max(0, int(seconds))}s"
