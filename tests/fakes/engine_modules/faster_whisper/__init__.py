"""A fake ``faster_whisper`` for the helper's tests. It records what the helper does with it, in order, and gives
segments the way the real one does (a generator, so a failure can come after the first one). See ``fake_record.py``."""

import json
from dataclasses import dataclass

import fake_record

if fake_record.fails("fw_import"):
    raise ImportError("fake: faster_whisper is not installed")
fake_record.note("import faster_whisper")


@dataclass
class Word:
    """The real engine's ``Word`` (start, end, word, probability): the text is called ``word``."""

    start: float
    end: float
    word: str
    probability: float = 1.0


@dataclass
class Segment:
    start: float
    end: float
    text: str
    words: list | None = None


class _SegmentWithBrokenWords(Segment):
    """A segment whose ``words`` cannot be read (the engine failing while a caption's words are looked at)."""

    @property
    def words(self):
        raise RuntimeError("fake: the words of this segment cannot be read")

    @words.setter
    def words(self, value) -> None:
        pass


@dataclass
class Info:
    duration: float
    language: str = "en"


def _even_words(start: float, end: float, text: str) -> list[Word]:
    tokens = text.split()
    count = max(1, len(tokens))
    edges = [round(start + (end - start) * number / count, 3) for number in range(count)] + [end]
    return [Word(edges[number], edges[number + 1], " " + token) for number, token in enumerate(tokens)]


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
        return self._segments(options.get("word_timestamps") is True), Info(fake_record.duration(), fake_record.language())

    def _segments(self, with_words: bool):
        if fake_record.fails("before_first"):
            raise RuntimeError("fake: CUDA failed before the first segment")
        for number, (start, end, text, *rest) in enumerate(fake_record.segments(), start=1):
            if not with_words:
                words = None
            elif rest:
                words = None if rest[0] is None else [Word(a, b, word) for a, b, word in rest[0]]
            else:
                words = _even_words(start, end, text)
            kind = _SegmentWithBrokenWords if fake_record.words_fail() == number else Segment
            yield kind(start, end, text, words)
            if number == 1 and fake_record.fails("after_first"):
                raise RuntimeError("fake: CUDA failed after the first segment")
