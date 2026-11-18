"""A fake ``faster_whisper`` for the helper's tests. It records what the helper does with it, in order, and gives
segments the way the real one does (a generator, so a failure can come after the first one). See ``fake_record.py``."""

import json
from dataclasses import dataclass

import fake_record

if fake_record.fails("fw_import"):
    raise ImportError("fake: faster_whisper is not installed")
fake_record.note("import faster_whisper")


@dataclass
class Segment:
    start: float
    end: float
    text: str


@dataclass
class Info:
    duration: float


class _Extractor:
    def __call__(self, audio):
        fake_record.note(f"feature_extractor {len(audio)}")
        return audio


class WhisperModel:
    def __init__(self, path: str, **options) -> None:
        fake_record.note("WhisperModel " + json.dumps({"path": path, **options}, sort_keys=True))
        if fake_record.fails("model_load"):
            raise RuntimeError("fake: CUDA failed with error out of memory")
        self.feature_extractor = _Extractor()

    def encode(self, features) -> None:
        fake_record.note("encode")
        if fake_record.fails("encode"):
            raise RuntimeError("fake: CUDA failed in encode")


class BatchedInferencePipeline:
    def __init__(self, model: WhisperModel) -> None:
        fake_record.note("BatchedInferencePipeline")

    def transcribe(self, audio, **options):
        fake_record.note("transcribe " + json.dumps({"samples": len(audio), **options}, sort_keys=True))
        return self._segments(), Info(fake_record.duration())

    def _segments(self):
        if fake_record.fails("before_first"):
            raise RuntimeError("fake: CUDA failed before the first segment")
        for number, (start, end, text) in enumerate(fake_record.segments(), start=1):
            yield Segment(start, end, text)
            if number == 1 and fake_record.fails("after_first"):
                raise RuntimeError("fake: CUDA failed after the first segment")
