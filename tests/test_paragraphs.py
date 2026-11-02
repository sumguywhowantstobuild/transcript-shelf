"""Timed paragraphs: where they break, that no word is lost, and how the times are written."""

from pathlib import Path

import pytest

from study_transcriber.captions import Cue, parse_srt
from study_transcriber.paragraphs import Paragraph, format_time, group, youtube_time_link

LONG_SRT = Path(__file__).parent / "data" / "long.srt"


def cues_every(step: float, count: int, text: str = "word") -> list[Cue]:
    """Cues that follow each other with no gap: [0, step], [step, 2 * step], ..."""
    return [Cue(i * step, (i + 1) * step, f"{text}{i}") for i in range(count)]


def words(cues: list[Cue]) -> list[str]:
    return [word for cue in cues for word in cue.text.split()]


def test_no_cues_make_no_paragraphs():
    assert group([]) == []


def test_one_cue_makes_one_paragraph():
    assert group([Cue(3.0, 5.0, "hello")]) == [Paragraph(3.0, "hello")]


def test_cues_are_joined_with_single_spaces():
    assert group([Cue(0, 2, "a"), Cue(2, 4, "b c"), Cue(4, 6, "d")]) == [Paragraph(0, "a b c d")]


def test_break_at_sentence_after_60s():
    # cues every 5 s; the cue 60-65 holds the end of a sentence at 62 s
    cues = cues_every(5, 20)
    cues[12] = Cue(60, 65, "and that is that.")
    paragraphs = group(cues)
    assert [p.start for p in paragraphs] == [0, 65]
    assert paragraphs[1].text.startswith("word13 ")


def test_no_break_at_a_sentence_end_before_60s():
    cues = cues_every(5, 8)
    cues[3] = Cue(15, 20, "A sentence end.")
    assert len(group(cues)) == 1


@pytest.mark.parametrize("first", [0.0, 10.0, 3600.5])
def test_the_sentence_threshold_is_exactly_60_seconds(first):
    just_short = [Cue(first, first + 59.999, "a."), Cue(first + 59.999, first + 61, "b")]
    exactly = [Cue(first, first + 60.0, "a."), Cue(first + 60.0, first + 61, "b")]
    assert group(just_short) == [Paragraph(first, "a. b")]
    assert group(exactly) == [Paragraph(first, "a."), Paragraph(first + 60.0, "b")]


def test_sentence_end_marks():
    for mark in ".?!…":
        cues = [Cue(0, 61, f"long{mark}"), Cue(61, 62, "next")]
        assert [p.start for p in group(cues)] == [0, 61], mark
    for mark in ",;:)\"'-":
        assert len(group([Cue(0, 61, f"long{mark}"), Cue(61, 62, "next")])) == 1, mark


def test_a_sentence_end_is_read_past_trailing_spaces():
    assert [p.start for p in group([Cue(0, 61, "long. "), Cue(61, 62, "next")])] == [0, 61]


def test_break_at_pause():
    paused = group([Cue(0, 5, "a"), Cue(7.0, 9, "b")])  # a gap of 2.0 s
    assert [p.start for p in paused] == [0, 7.0]
    near = group([Cue(0, 5, "a"), Cue(6.9, 9, "b")])  # a gap of 1.9 s
    assert near == [Paragraph(0, "a b")]


def test_a_pause_is_measured_in_whole_milliseconds():
    # 2.3 - 0.3 is 1.9999999999999998 in floating point, and still a pause of 2 seconds
    assert len(group([Cue(0, 0.3, "a"), Cue(2.3, 4, "b")])) == 2
    assert len(group([Cue(0, 1.8, "a"), Cue(3.8, 5, "b")])) == 2
    assert len(group([Cue(0, 0.3, "a"), Cue(2.299, 4, "b")])) == 1


def test_cues_that_overlap_do_not_break():
    assert len(group([Cue(0, 5, "a"), Cue(4, 8, "b")])) == 1


def test_hard_cap_90s():
    cues = cues_every(3, 200)  # continuous, no punctuation, no pauses: 10 minutes
    paragraphs = group(cues)
    assert len(paragraphs) > 1
    ends = [c.end for c in cues]
    starts = [p.start for p in paragraphs]
    for first, after in zip(starts, starts[1:] + [ends[-1]]):
        assert after - first <= 90
    assert " ".join(p.text for p in paragraphs).split() == words(cues)


def test_cue_that_ends_exactly_90s_after_the_start_is_kept():
    paragraphs = group(cues_every(30, 4))  # 0-30, 30-60, 60-90, 90-120
    assert [p.start for p in paragraphs] == [0, 90]


def test_cap_with_29s_cues():
    cues = [Cue(0, 29, "a"), Cue(29, 58, "b"), Cue(58, 87, "c"), Cue(87, 116, "d")]
    assert group(cues) == [Paragraph(0, "a b c"), Paragraph(87, "d")]


def test_a_first_cue_longer_than_the_cap_is_kept_whole():
    cues = [Cue(0, 100, "one two three"), Cue(100, 103, "four")]
    assert group(cues) == [Paragraph(0, "one two three"), Paragraph(100, "four")]
    assert group([Cue(10, 200, "x")]) == [Paragraph(10, "x")]


def test_a_new_paragraph_restarts_the_clock():
    # after the break at 87 the next cap is measured from 87, not from 0
    paragraphs = group(cues_every(29, 9))
    assert [p.start for p in paragraphs] == [0, 87, 174]


def test_a_pause_inside_a_long_run_restarts_the_clock():
    cues = [Cue(0, 50, "a"), Cue(53, 100, "b"), Cue(100, 140, "c")]  # the pause at 50-53; 53 + 90 = 143
    assert group(cues) == [Paragraph(0, "a"), Paragraph(53, "b c")]


def test_format_time():
    assert [format_time(s) for s in (0, 64, 3599, 3600, 4000.9)] == ["0:00", "1:04", "59:59", "1:00:00", "1:06:40"]


def test_format_time_on_large_and_odd_values():
    assert format_time(36000) == "10:00:00" and format_time(0.9) == "0:00" and format_time(-5) == "0:00"
    assert format_time(7384.99) == "2:03:04"


def test_youtube_time_link_from_id():
    assert youtube_time_link("dQw4w9WgXcQ", 64.7) == "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=64s"


def test_youtube_time_link_cannot_be_bent_by_the_id():
    link = youtube_time_link("a&t=1)](http://evil.example/ x", 5)
    assert link == "https://www.youtube.com/watch?v=a%26t%3D1%29%5D%28http%3A%2F%2Fevil.example%2F%20x&t=5s"
    assert youtube_time_link("-abc_DEF123", 0) == "https://www.youtube.com/watch?v=-abc_DEF123&t=0s"


def test_long_file_keeps_every_word():
    text = LONG_SRT.read_text(encoding="utf-8")
    cues = parse_srt(text)
    expected = [word for line in text.splitlines() if line.strip() and not line.strip().isdigit()
                and "-->" not in line for word in line.split()]
    paragraphs = group(cues)
    assert len(words(cues)) == len(expected)
    assert " ".join(p.text for p in paragraphs).split() == expected  # same words, same order
    assert len(expected) > 1000


def test_long_file_shape():
    cues = parse_srt(LONG_SRT.read_text(encoding="utf-8"))
    paragraphs = group(cues)
    assert len(cues) == 240 and cues[-1].end > 7100  # two hours
    starts = [p.start for p in paragraphs]
    assert starts == sorted(set(starts)) and starts[0] == 0
    ends = starts[1:] + [cues[-1].end]
    # a paragraph holds whole cues and a cue here is at most 30 s, so none runs past 90 s
    assert max(after - first for first, after in zip(starts, ends)) <= 90
    assert len(paragraphs) > 60


@pytest.mark.parametrize("step", [0.5, 7, 29, 31])
def test_every_cue_length_keeps_all_words_in_order(step):
    cues = cues_every(step, 400)
    assert " ".join(p.text for p in group(cues)).split() == words(cues)
