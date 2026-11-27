"""Shared by the fake engine modules (``onnxruntime``, ``numpy``, ``faster_whisper`` in this folder), which stand in
for the real engine in the helper's tests. Not an engine module itself.

FAKE_ENGINE_ORDER_LOG  a file; each event the fake modules see is appended as one line, in the order it happens
FAKE_ENGINE_FAIL       the one thing that goes wrong: ort_import | ort_call | numpy_import | fw_import | model_load
                       | encode | before_first (the engine fails before it gives any segment)
                       | after_first (it fails after the first segment)
FAKE_ENGINE_SEGMENTS   a JSON list of [start, end, text] or [start, end, text, words] (the default is two segments);
                       words is a list of [start, end, word], or null for a segment the engine gave no words for;
                       without a fourth item the fake splits the text into evenly timed words (a leading space each,
                       the way the engine writes them)
FAKE_ENGINE_DURATION   the audio length the fake reports, in seconds (default 20)
FAKE_ENGINE_LANGUAGE   the language the fake detects (default en)
FAKE_ENGINE_WORDS_FAIL the number (from 1) of the segment whose ``words`` raises when read
Like the real engine, the fake gives no words at all unless the call passed ``word_timestamps=True``.
"""

import json
import os

DEFAULT_SEGMENTS = [[0.0, 4.0, "Hello and welcome."], [4.0, 9.5, "Today we use Claude Code to build a small tool."]]


def note(event: str) -> None:
    path = os.environ.get("FAKE_ENGINE_ORDER_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(event + "\n")


def fails(what: str) -> bool:
    return os.environ.get("FAKE_ENGINE_FAIL") == what


def segments() -> list[list]:
    given = json.loads(os.environ.get("FAKE_ENGINE_SEGMENTS", "null"))
    return DEFAULT_SEGMENTS if given is None else given


def duration() -> float:
    return float(os.environ.get("FAKE_ENGINE_DURATION", "20"))


def language() -> str:
    return os.environ.get("FAKE_ENGINE_LANGUAGE", "en")


def words_fail() -> int | None:
    value = os.environ.get("FAKE_ENGINE_WORDS_FAIL")
    return int(value) if value else None
