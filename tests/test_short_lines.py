"""The short subtitle lines (design 2026-11-26-short-subtitle-lines-design.md, sections 1 and 2): ``short_lines`` and the
two writers of the engine helper, called directly on hand-written captions. A caption is ``(start, end, text, words)``
in seconds and a word is ``(start, end, text)``; the result is a list of ``Subtitle(start_ms, end_ms, lines)``.

The words are made up here. Times are written in whole milliseconds and turned into seconds, so a test reads like the
timeline the file is written on. ``AUDIO`` is long enough that the end of the audio never limits a subtitle unless a
test says so.
"""

import json
import random
import time
from pathlib import Path

import pytest

from study_transcriber import engine_helper
from study_transcriber.captions import Cue, parse_srt
from study_transcriber.engine_helper import (
    ShortLinesError, Subtitle, clean_text, ms_time, short_block, short_lines, srt_block, srt_time, to_ms,
)

AUDIO = 600.0
FIXTURE = Path(__file__).parent / "data" / "short_lines_fixture.json"


# -- hand-written captions ------------------------------------------------------------------------------------------


def caption_of(words, start=None, end=None):
    """A caption over the words: its text is the words joined (as the engine writes it) and, unless given, its
    start and end are the earliest start and the latest end."""
    return (min(w[0] for w in words) if start is None else start, max(w[1] for w in words) if end is None else end,
            "".join(w[2] for w in words), list(words))


def back_to_back(tokens, t0=0, step=300):
    """Words with a leading space each (the way the engine writes them), one after another, ``step`` ms each."""
    words, clock = [], t0
    for token in tokens:
        words.append((clock / 1000, (clock + step) / 1000, " " + token))
        clock += step
    return words


def spoken(text, t0=0, step=300):
    return caption_of(back_to_back(text.split(" "), t0, step))


def timed(*spec):
    """Words from ``(text, start_ms, end_ms)``, each with its leading space."""
    return [(start / 1000, end / 1000, " " + text) for text, start, end in spec]


def build(captions, language="en", audio_end=AUDIO):
    return short_lines(captions, language, audio_end)


def shown(result):
    return [(sub.start_ms, sub.end_ms, sub.lines) for sub in result]


def lines_of(result):
    return [sub.lines for sub in result]


def spans(tokens, length=900, pauses=None):
    """Words of ``length`` ms one after another, with ``pauses[i]`` ms of silence after word ``i``."""
    pauses, words, clock = pauses or {}, [], 0
    for index, token in enumerate(tokens):
        words.append(((clock) / 1000, (clock + length) / 1000, " " + token))
        clock += length + pauses.get(index, 0)
    return caption_of(words)


LETTERS = [chr(ord("a") + number) * 4 for number in range(17)]  # aaaa bbbb ... qqqq: 17 four-letter words
SENTENCE_TEXT = "This is the first sentence which is quite long indeed."  # 54 characters: past the 42 of one line
FIRST_LINES = ("This is the first sentence", "which is quite long indeed.")
JAPANESE_A = "あいうえおかきくけこさしす"  # 13 characters
JAPANESE_B = "せそたちつてとなにぬねのは"  # 13 characters


# -- the writers (section 2, the end) ---------------------------------------------------------------------------------


def test_one_formatter_gives_the_same_stamp_for_seconds_and_for_milliseconds():
    assert srt_time(1.234) == "00:00:01,234" and ms_time(1234) == "00:00:01,234"


@pytest.mark.parametrize("milliseconds, shown_as", [(0, "00:00:00,000"), (3_723_004, "01:02:03,004"),
                                                    (359_999_999, "99:59:59,999"), (-5, "00:00:00,000"),
                                                    (400_000_000, "99:59:59,999")])
def test_the_millisecond_formatter(milliseconds, shown_as):
    assert ms_time(milliseconds) == shown_as


def test_the_long_captions_bytes_are_unchanged_by_the_new_formatter():
    assert srt_block(3, 1.5, 4.25, "Hello there.") == "3\n00:00:01,500 --> 00:00:04,250\nHello there.\n\n"
    assert srt_block(1, 5.0, 4.0, "x") == "1\n00:00:05,000 --> 00:00:05,000\nx\n\n"  # never ends before it starts
    assert srt_block(2, 1.234, 2.5, "x") == "2\n00:00:01,234 --> 00:00:02,500\nx\n\n"
    assert srt_time(59.9996) == "00:01:00,000" and srt_time(-1) == "00:00:00,000" and srt_time(400000) == "99:59:59,999"


def test_a_short_block_takes_milliseconds_and_keeps_its_line_break():
    assert short_block(7, 1234, 2500, ("One line.",)) == "7\n00:00:01,234 --> 00:00:02,500\nOne line.\n\n"
    two = short_block(8, 3000, 4000, ("First line", "second line"))
    assert two == "8\n00:00:03,000 --> 00:00:04,000\nFirst line\nsecond line\n\n"
    assert parse_srt(two) == [Cue(3.0, 4.0, "First line second line")]  # the tool reads two lines as one cue


@pytest.mark.parametrize("lines", [(), ("a", "b", "c")])
def test_a_short_block_holds_one_or_two_lines(lines):
    with pytest.raises(ValueError):
        short_block(1, 0, 1000, lines)


def test_the_subtitle_is_a_plain_value():
    assert Subtitle(0, 1000, ("a",)) == Subtitle(start_ms=0, end_ms=1000, lines=("a",))
    assert engine_helper.SUBTITLES_NAME == "subtitles.srt"


# -- the line limit ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("language, limit", [("en", 42), ("tl", 42), ("ko", 42), ("th", 42), (None, 42), ("ja", 13),
                                             ("zh", 16), ("yue", 16)])
def test_the_line_limit_by_language(language, limit):
    assert engine_helper.line_limit(language) == limit


# -- limits: one line, two lines, no valid split, the 7 s span ---------------------------------------------------------


def test_a_short_run_is_one_line():
    assert shown(build([spoken("Hello there friend.")])) == [(0, 1400, ("Hello there friend.",))]


def test_a_longer_run_is_two_balanced_lines():
    text = "Please remember to bring your own notebook and a sharpened pencil tomorrow"  # 74 characters
    assert shown(build([spoken(text)])) == [
        (0, 4100, ("Please remember to bring your own", "notebook and a sharpened pencil tomorrow"))]


def test_a_run_under_two_lines_with_no_valid_split_is_cut_where_it_stands():
    # a (30) b (20) c (30): 82 characters, under 2 x 42, but no word boundary gives two lines of 42 at most.
    a, b, c = "a" * 30, "b" * 20, "c" * 30
    assert shown(build([spoken(f"{a} {b} {c}")])) == [(0, 600, (a, b)), (600, 2100, (c,))]


def test_the_seven_second_span_ends_a_subtitle():
    # eight words of one second: seven fit (span exactly 7 s), the eighth makes 8 s. Cut at the latest boundary.
    caption = spoken("aa bb cc dd ee ff gg hh", step=1000)
    assert shown(build([caption])) == [(0, 6000, ("aa bb cc dd ee ff",)), (6000, 8500, ("gg hh",))]


def test_seven_seconds_exactly_still_fits():
    caption = spoken("aa bb cc dd ee ff gg", step=1000)
    assert lines_of(build([caption])) == [("aa bb cc dd ee ff gg",)]


def test_the_same_words_under_each_languages_limit():
    caption = spoken("aaaaaaa bbbbbbb ccccccc ddddddd")  # 31 characters
    two_lines = ("aaaaaaa bbbbbbb", "ccccccc ddddddd")
    assert shown(build([caption], "en")) == [(0, 1700, ("aaaaaaa bbbbbbb ccccccc ddddddd",))]
    assert shown(build([caption], "zh")) == [(0, 1700, two_lines)]
    assert shown(build([caption], "yue")) == [(0, 1700, two_lines)]
    assert shown(build([caption], "ja")) == [(0, 600, ("aaaaaaa", "bbbbbbb")), (600, 1700, ("ccccccc", "ddddddd"))]


# -- closing and cutting ----------------------------------------------------------------------------------------------


def test_a_sentence_end_closes_a_subtitle_that_holds_a_line_or_more():
    caption = spoken(SENTENCE_TEXT + " And a second one follows.")
    assert shown(build([caption])) == [(0, 3000, FIRST_LINES), (3000, 5000, ("And a second one follows.",))]


def test_a_sentence_end_before_a_line_is_full_closes_nothing():
    assert shown(build([spoken("Hi there. Welcome all.")])) == [(0, 1700, ("Hi there. Welcome all.",))]


def test_a_pause_of_one_second_closes_a_subtitle_and_nine_tenths_does_not():
    first = timed(("one", 0, 300), ("two", 300, 600), ("three", 600, 900))

    def after(gap):
        start = 900 + gap
        return timed(("four", start, start + 300), ("five", start + 300, start + 600), ("six", start + 600, start + 900))

    closed = build([caption_of(first + after(1000))])
    assert shown(closed) == [(0, 1400, ("one two three",)), (1900, 3300, ("four five six",))]
    joined = build([caption_of(first + after(900))])
    assert shown(joined) == [(0, 3200, ("one two three four five six",))]


@pytest.mark.parametrize("tokens, pauses, expected", [
    # the sentence end (word 2) beats the later clause end and pause
    (["aaaaa", "bbbbb", "ccccc.", "ddddd", "eeeee,", "fffff", "ggggg", "hhhhh"], {3: 500},
     [("aaaaa bbbbb ccccc.",), ("ddddd eeeee, fffff ggggg hhhhh",)]),
    # no sentence end: the latest clause end (word 4) beats the pause
    (["aaaaa", "bbbbb", "ccccc,", "ddddd", "eeeee,", "fffff", "ggggg", "hhhhh"], {3: 500},
     [("aaaaa bbbbb ccccc, ddddd eeeee,",), ("fffff ggggg hhhhh",)]),
    # no mark: a pause of 0.5 s (exactly) is the boundary
    (["aaaaa", "bbbbb", "ccccc", "ddddd", "eeeee", "fffff", "ggggg", "hhhhh"], {3: 500},
     [("aaaaa bbbbb ccccc ddddd",), ("eeeee fffff ggggg hhhhh",)]),
    # a pause of 0.499 s is no pause: any boundary, the latest
    (["aaaaa", "bbbbb", "ccccc", "ddddd", "eeeee", "fffff", "ggggg", "hhhhh"], {3: 499},
     [("aaaaa bbbbb ccccc ddddd eeeee fffff",), ("ggggg hhhhh",)]),
    # two pauses: the latest one in the class
    (["aaaaa", "bbbbb", "ccccc", "ddddd", "eeeee", "fffff", "ggggg", "hhhhh"], {2: 500, 4: 500},
     [("aaaaa bbbbb ccccc ddddd eeeee",), ("fffff ggggg hhhhh",)]),
    # nothing at all: any word boundary, the latest
    (["aaaaa", "bbbbb", "ccccc", "ddddd", "eeeee", "fffff", "ggggg", "hhhhh"], {},
     [("aaaaa bbbbb ccccc ddddd eeeee fffff",), ("ggggg hhhhh",)]),
], ids=["sentence-first", "clause-latest", "pause-500", "pause-499", "pause-latest", "any-latest"])
def test_where_a_must_cut_goes_each_class_in_order(tokens, pauses, expected):
    # eight words of 0.9 s: the eighth makes the span 7.2 s (more than 7), so the run is cut inside.
    assert lines_of(build([spans(tokens, pauses=pauses)])) == expected


def test_a_cut_needs_two_words_before_it():
    # the first word ends a sentence, but a cut after one word is never taken
    tokens = ["extraordinarily.", "bbbbb", "ccccc", "ddddd", "eeeee", "fffff", "ggggg", "hhhhh"]
    assert lines_of(build([spans(tokens)])) == [("extraordinarily. bbbbb ccccc", "ddddd eeeee fffff"),
                                                ("ggggg hhhhh",)]


@pytest.mark.parametrize("second, expected", [
    ("bbbbbb.", [("aaaaaa bbbbbb.",), ("ccccc ddddd eeeee fffff ggggg hhhhh",)]),  # 14 characters before the cut
    ("bbbbb.", [("aaaaaa bbbbb. ccccc ddddd eeeee fffff",), ("ggggg hhhhh",)]),  # 13: less than L / 3 = 14
], ids=["14-characters", "13-characters"])
def test_a_cut_needs_a_third_of_a_line_before_it(second, expected):
    tokens = ["aaaaaa", second, "ccccc", "ddddd", "eeeee", "fffff", "ggggg", "hhhhh"]
    assert lines_of(build([spans(tokens)])) == expected


def test_the_latest_boundary_of_the_best_class_in_a_run_cut_by_length():
    # seventeen four-letter words: sixteen fit, the seventeenth does not; no mark, so the latest boundary
    caption = spoken(" ".join(LETTERS), step=200)
    first = ("aaaa bbbb cccc dddd eeee ffff gggg", "hhhh iiii jjjj kkkk llll mmmm nnnn oooo")
    assert lines_of(build([caption])) == [first, ("pppp qqqq",)]


def test_a_one_word_subtitle_followed_by_a_word_longer_than_a_line():
    long_word = "x" * 50
    words = [(0.0, 0.3, " Hi"), (0.3, 0.8, " " + long_word)]
    assert shown(build([caption_of(words)])) == [(0, 300, ("Hi",)), (300, 2800, (long_word,))]


# -- single words -----------------------------------------------------------------------------------------------------


def test_a_single_word_longer_than_a_line_is_written_on_one_line():
    word = "y" * 50
    assert shown(build([caption_of([(0.0, 0.5, " " + word)])])) == [(0, 2500, (word,))]


def test_a_single_word_spoken_for_more_than_seven_seconds_keeps_its_whole_time():
    assert shown(build([caption_of([(0.0, 9.0, " Hello")])])) == [(0, 9000, ("Hello",))]


def test_the_last_word_of_a_caption_that_stands_alone_takes_a_word_from_the_subtitle_before():
    words = timed(("one", 0, 1000), ("two", 1000, 2000), ("three", 2000, 3000), ("four", 3000, 4000),
                  ("five", 4000, 7500))
    assert shown(build([caption_of(words)])) == [(0, 3000, ("one two three",)), (3000, 8000, ("four five",))]


def test_a_sentence_end_that_did_not_close_the_subtitle_does_not_stop_the_move():
    words = timed(("one", 0, 1000), ("two", 1000, 2000), ("three", 2000, 3000), ("four.", 3000, 4000),
                  ("five", 4000, 7500))
    assert shown(build([caption_of(words)])) == [(0, 3000, ("one two three",)), (3000, 8000, ("four. five",))]


def test_a_sentence_end_that_closed_the_subtitle_stops_the_move():
    caption = spoken(SENTENCE_TEXT + " Okay")
    assert shown(build([caption])) == [(0, 3000, FIRST_LINES), (3000, 3830, ("Okay",))]


@pytest.mark.parametrize("gap, expected", [
    (900, [(0, 3000, ("one two three",)), (3000, 8900, ("four five",))]),  # only 0.9 s: the move is made
    (1000, [(0, 4500, ("one two three four",)), (5000, 9000, ("five",))]),  # 1 s: that pause closed the subtitle
])
def test_a_pause_before_the_single_last_word_stops_the_move_only_from_one_second(gap, expected):
    words = timed(("one", 0, 1000), ("two", 1000, 2000), ("three", 2000, 3000), ("four", 3000, 4000),
                  ("five", 4000 + gap, 8500 if gap == 1000 else 8400))
    assert shown(build([caption_of(words)])) == expected


# -- lines (step 6) ---------------------------------------------------------------------------------------------------


def test_a_line_break_goes_after_a_punctuation_mark_when_the_lines_stay_balanced_enough():
    # after the comma 21 and 34 characters (21 is more than half of 34); after the next word 28 and 27 balance better
    caption = spoken("aaaaaa bbbbbb cccccc, dddddd eeeeee ffffff gggggg hhhhhh")
    assert shown(build([caption])) == [
        (0, 2900, ("aaaaaa bbbbbb cccccc,", "dddddd eeeeee ffffff gggggg hhhhhh"))]


def test_a_punctuation_mark_with_a_short_line_less_than_half_the_other_is_not_preferred():
    # after the comma 6 and 41 characters: not balanced enough, so the most balanced boundary (the later one of two
    # ties, the longer line at the bottom) is taken
    caption = spoken("a b c, dddddd eeeeee ffffff gggggg hhhhhh iiiiii")
    assert lines_of(build([caption])) == [("a b c, dddddd eeeeee", "ffffff gggggg hhhhhh iiiiii")]


def test_of_two_qualifying_punctuation_marks_the_more_balanced_one_is_taken():
    caption = spoken("aaaaaa bbbbbb cccccc, dddddd eeeeee, ffffff gggggg hhhhhh")
    assert lines_of(build([caption])) == [("aaaaaa bbbbbb cccccc,", "dddddd eeeeee, ffffff gggggg hhhhhh")]


def test_the_longer_line_goes_at_the_bottom_when_two_boundaries_balance_equally():
    caption = spoken("alphas bravos deltas foo hotels indias juliet")  # 20 and 24, or 24 and 20
    assert shown(build([caption])) == [(0, 2600, ("alphas bravos deltas", "foo hotels indias juliet"))]


def test_a_one_or_two_word_top_line_is_a_last_resort_not_a_choice():
    # the two-word top line (31 and 23) would balance best, but a three-word top line is possible
    caption = spoken(f"{'p' * 15} {'q' * 15} aa bb cc dd ee ff gg hh")
    assert lines_of(build([caption])) == [(f"{'p' * 15} {'q' * 15} aa", "bb cc dd ee ff gg hh")]


def test_a_one_word_top_line_is_taken_when_nothing_else_gives_two_lines_of_a_line_or_less():
    one, two, three = "a" * 30, "b" * 10, "c" * 30  # 30 and 41, or 41 and 30: the longer line at the bottom
    assert lines_of(build([spoken(f"{one} {two} {three}")])) == [(one, f"{two} {three}")]


def test_a_japanese_caption_has_lines_without_spaces_and_its_text_checks():
    words = [(0.0, 0.3, "今日は"), (0.3, 0.6, "とても"), (0.6, 0.9, "いい"), (0.9, 1.2, "天気"), (1.2, 1.5, "ですね。"),
             (1.5, 1.8, "明日も"), (1.8, 2.1, "晴れる"), (2.1, 2.4, "でしょう。")]
    caption = caption_of(words)
    assert shown(build([caption], "ja")) == [(0, 1500, ("今日はとてもいい", "天気ですね。")),
                                             (1500, 2900, ("明日も晴れるでしょう。",))]


# -- timing (step 7) --------------------------------------------------------------------------------------------------


def test_a_subtitle_stays_half_a_second_after_the_speech():
    assert shown(build([caption_of([(0.0, 1.0, " Hi.")])])) == [(0, 1500, ("Hi.",))]


def test_a_subtitle_stays_at_least_830_ms():
    assert shown(build([caption_of([(0.0, 0.2, " Hi.")])])) == [(0, 830, ("Hi.",))]


def test_a_subtitle_stays_for_twenty_characters_a_second_when_the_silence_allows_it():
    caption = spoken("aaaaaaa bbbbbbb ccccccc ddddddd eeeeeee", step=200)  # 39 characters spoken in a second
    assert shown(build([caption])) == [(0, 1950, ("aaaaaaa bbbbbbb ccccccc ddddddd eeeeeee",))]


def test_it_does_not_stay_that_long_when_the_next_subtitle_comes_first():
    first = spoken("aaaaaaa bbbbbbb ccccccc ddddddd eeeeeee", step=200)
    second = caption_of([(1.5, 1.8, " Next.")])
    assert shown(build([first, second])) == [
        (0, 1416, ("aaaaaaa bbbbbbb ccccccc ddddddd eeeeeee",)), (1500, 2330, ("Next.",))]


def test_the_reading_speed_counts_the_characters_before_the_text_is_wrapped():
    # 60 characters in two lines of 29 and 30 (the space at the break is not in either): 60 x 50 ms
    words = ["aaaaaaaaa", "bbbbbbbbb", "ccccccccc", "ddddddddd", "eeeeeeeee", "ffffffffff"]
    caption = caption_of(back_to_back(words, step=200))
    assert shown(build([caption])) == [(0, 3000, ("aaaaaaaaa bbbbbbbbb ccccccccc", "ddddddddd eeeeeeeee ffffffffff"))]


def test_two_frames_are_left_before_the_next_subtitle_on_the_written_timeline():
    first = caption_of([(0.0, 0.2, " Hi")])
    second = caption_of([(0.722, 1.2, " Next")])
    assert shown(build([first, second])) == [(0, 638, ("Hi",)), (722, 1700, ("Next",))]


def test_a_gap_under_two_frames_ends_the_subtitle_at_its_own_last_word():
    first = caption_of([(0.0, 0.2, " Hi")])
    second = caption_of([(0.25, 0.7, " Next")])
    assert shown(build([first, second])) == [(0, 200, ("Hi",)), (250, 1200, ("Next",))]


def test_continuous_speech_leaves_no_gap():
    first = caption_of([(0.0, 0.2, " Hi")])
    second = caption_of([(0.2, 0.7, " Next")])
    assert shown(build([first, second])) == [(0, 200, ("Hi",)), (200, 1200, ("Next",))]


def test_the_next_captions_first_subtitle_is_the_limit_of_the_last_one_before():
    first = spoken("Hello there friend.")  # would stay until 1400
    second = caption_of([(1.0, 1.4, " Again")])
    assert shown(build([first, second])) == [(0, 916, ("Hello there friend.",)), (1000, 1900, ("Again",))]


def test_the_end_of_the_audio_limits_the_last_subtitle_in_whole_milliseconds():
    caption = caption_of([(0.0, 1.2, " Hi.")])
    assert shown(build([caption], audio_end=1.2346)) == [(0, 1234, ("Hi.",))]
    assert shown(build([caption], audio_end=30.0)) == [(0, 1700, ("Hi.",))]


def test_a_stamp_never_goes_past_what_the_format_holds():
    caption = caption_of([(359_999.0, 359_999.9, " Hi.")])  # half a second more would be past 99:59:59,999
    assert build([caption], audio_end=1_000_000.0)[-1].end_ms == 359_999_999


def test_a_middle_subtitle_that_collapses_to_no_time_is_repaired_with_room_for_a_millisecond():
    before = caption_of([(0.0, 0.5, " Hi")])
    instant = caption_of([(0.6, 0.6, " Um")])
    after = caption_of([(0.65, 1.0, " Next")])
    assert shown(build([before, instant, after])) == [(0, 516, ("Hi",)), (600, 601, ("Um",)), (650, 1500, ("Next",))]


def test_a_middle_subtitle_that_collapses_to_no_time_is_refused_without_room():
    before = caption_of([(0.0, 0.5, " Hi")])
    instant = caption_of([(0.6, 0.6, " Um")])
    after = caption_of([(0.6, 1.0, " Next")])
    with pytest.raises(ShortLinesError):
        build([before, instant, after])


def test_a_last_subtitle_with_exactly_a_millisecond_of_audio_left_is_an_ordinary_success():
    caption = caption_of([(1.0, 1.0, " Hi")])
    assert shown(build([caption], audio_end=1.0015)) == [(1000, 1001, ("Hi",))]


def test_a_last_subtitle_with_no_audio_left_is_refused():
    with pytest.raises(ShortLinesError):
        build([caption_of([(1.0, 1.0, " Hi")])], audio_end=1.0005)


@pytest.mark.parametrize("start, end, limit, repaired", [
    (600, 600, 650, 601),  # room for one millisecond: the end is one after the start
    (600, 590, 601, 601),  # an end before the start is no end at all
    (600, 600, 600, 600),  # no room: left as it is, for the check to refuse
    (600, 700, 650, 700),  # a positive time is kept whatever the limit
    (600, 601, 600, 601),
])
def test_the_one_millisecond_repair_with_given_bounds(start, end, limit, repaired):
    assert engine_helper.repair_end(start, end, limit) == repaired


# -- marks ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, mark", [
    (" end.", "sentence"), (" end?", "sentence"), (" end!", "sentence"), (" end…", "sentence"), (" end...", "sentence"),
    (' end."', "sentence"), (" end.'", "sentence"), (" end.”", "sentence"), (" end.’", "sentence"),
    (" end.)", "sentence"), (" end.]", "sentence"), (" end.」", "sentence"), (" end.』", "sentence"),
    (' end?")', "sentence"), (" end. ", "sentence"), (" 終わり。", "sentence"), (" 本当？", "sentence"),
    (" 行く！", "sentence"), (" 終わり。」", "sentence"),
    (" end,", "clause"), (" end;", "clause"), (" end:", "clause"), (' end,"', "clause"), (" end,)", "clause"),
    (" end,”", "clause"), (" 終わり、", "clause"), (" 終わり，", "clause"), (" 終わり；", "clause"), (" 終わり：", "clause"),
    (" 終わり、」", "clause"),
    (" end", None), (' "end"', None), (" (end)", None), (" 3.5", None), (" end.x", None), ("", None), (" ", None),
    (' ""', None),
])
def test_marks_a_sentence_end_and_a_clause_end_inside_closing_quotes_and_brackets(text, mark):
    assert engine_helper.word_mark(text) == mark


@pytest.mark.parametrize("closer", ['"', "'", "”", "’", ")", "]", "」", "』"])
def test_a_sentence_end_inside_a_closer_closes_a_subtitle(closer):
    caption = spoken(SENTENCE_TEXT.replace("indeed.", "indeed." + closer) + " And a second one follows.")
    assert lines_of(build([caption])) == [(FIRST_LINES[0], FIRST_LINES[1] + closer), ("And a second one follows.",)]


def test_a_clause_end_inside_a_closer_is_a_clause_end_for_a_cut():
    tokens = ["aaaaa", "bbbbb", 'ccccc,"', "ddddd", "eeeee,)", "fffff", "ggggg", "hhhhh"]
    assert lines_of(build([spans(tokens, pauses={3: 500})])) == [
        ('aaaaa bbbbb ccccc," ddddd eeeee,)',), ("fffff ggggg hhhhh",)]


def test_a_full_width_sentence_end_closes_a_japanese_subtitle_of_a_line_or_more():
    # 14 characters (L is 13) ending in 。 close the subtitle; the rest would have fitted with it
    words = [(0.0, 0.3, "今日は"), (0.3, 0.6, "とても"), (0.6, 0.9, "いい"), (0.9, 1.2, "天気"), (1.2, 1.5, "ですね。"),
             (1.5, 1.8, "はい")]
    assert lines_of(build([caption_of(words)], "ja")) == [("今日はとてもいい", "天気ですね。"), ("はい",)]


# -- words (step 1) ---------------------------------------------------------------------------------------------------


def test_a_zero_length_word_alone_keeps_its_own_time():
    caption = caption_of([(1.0, 1.0, " Hi")], start=0.0, end=2.0)
    assert shown(build([caption])) == [(1000, 1830, ("Hi",))]


def test_a_zero_length_first_word_takes_the_next_words_start():
    caption = caption_of([(0.4, 0.4, " a"), (0.5, 1.0, " b"), (1.0, 1.5, " c")], start=0.0, end=1.5)
    assert shown(build([caption])) == [(500, 2000, ("a b c",))]


def test_a_zero_length_last_word_takes_the_previous_words_end():
    caption = caption_of([(0.0, 0.5, " a"), (0.5, 1.0, " b"), (3.0, 3.0, " c")], start=0.0, end=3.0)
    assert shown(build([caption])) == [(0, 1500, ("a b c",))]


def test_several_zero_length_words_in_a_row_go_one_after_another():
    caption = caption_of([(0.0, 0.5, " a"), (3.0, 3.0, " b"), (4.0, 4.0, " c")], start=0.0, end=4.0)
    assert shown(build([caption])) == [(0, 1000, ("a b c",))]  # both at 0.5, not at 3 and 4


def test_several_zero_length_words_at_the_start_go_one_after_another():
    caption = caption_of([(0.2, 0.2, " x"), (0.3, 0.3, " y"), (0.6, 1.0, " b")], start=0.0, end=1.0)
    assert shown(build([caption])) == [(300, 1500, ("x y b",))]  # x takes y's start, y takes x's end


def test_a_leading_white_space_word_gives_its_text_to_the_next_word_and_its_time_is_dropped():
    words = [(0.0, 0.5, " "), (0.5, 1.0, " Hello"), (1.0, 1.5, " there")]
    assert shown(build([caption_of(words)])) == [(500, 2000, ("Hello there",))]


def test_a_trailing_white_space_word_gives_its_text_to_the_one_before_and_its_time_is_dropped():
    words = [(0.0, 0.5, " Hello"), (0.5, 1.0, " there"), (1.0, 9.0, " ")]
    assert shown(build([caption_of(words)])) == [(0, 1500, ("Hello there",))]


def test_a_white_space_word_in_the_middle_goes_to_the_next_word():
    words = [(0.0, 0.5, " a"), (0.5, 0.7, "\n"), (0.7, 1.0, " b")]
    assert shown(build([caption_of(words)])) == [(0, 1500, ("a b",))]


def test_a_caption_of_white_space_only_is_not_used():
    assert build([(0.0, 1.0, "  \n ", [(0.0, 1.0, " ")])]) == []
    assert build([]) == []


def test_a_caption_whose_words_are_all_white_space_is_refused():
    with pytest.raises(ShortLinesError):
        build([(0.0, 1.0, " x", [(0.0, 1.0, " ")])])


def test_a_word_outside_its_caption_is_clamped_to_it():
    caption = (1.0, 2.0, " a b", [(0.5, 1.5, " a"), (1.5, 2.5, " b")])
    assert shown(build([caption])) == [(1000, 2500, ("a b",))]


def test_an_interior_word_that_ends_after_the_last_word_is_not_cut_off():
    words = [(0.0, 1.0, " a"), (1.0, 3.0, " b"), (1.5, 2.0, " c")]
    assert shown(build([caption_of(words)])) == [(0, 3500, ("a b c",))]


# -- zero-length subtitles (step 5) -----------------------------------------------------------------------------------


def test_a_zero_length_subtitle_joins_the_one_before_when_it_still_fits():
    long_word = "x" * 50
    words = [(0.0, 0.3, " aaaa"), (0.3, 0.6, " bbbb"), (0.6, 0.9, " cccc"), (0.9, 1.2, " dddd."),
             (1.5, 1.5, " ee"), (1.7, 1.7, " ff"), (1.2, 1.7, " " + long_word)]
    # ee and ff are instantaneous (they take 1.2, the end of dddd.); a cut after the sentence end leaves them with the
    # long word's company impossible, so they stand as a subtitle of no time, which then joins the one before.
    assert shown(build([caption_of(words)])) == [(0, 1200, ("aaaa bbbb cccc dddd. ee ff",)),
                                                 (1200, 3700, (long_word,))]


def test_a_zero_length_first_subtitle_joins_the_one_after_it():
    long_word = "x" * 50
    words = [(0.0, 0.0, " aaaaaaa"), (0.0, 0.0, " bbbbbbb."), (0.0, 0.3, " cc"), (0.3, 0.6, " dd"), (0.6, 0.9, " ee"),
             (0.9, 1.2, " ff"), (1.2, 1.7, " " + long_word)]
    assert shown(build([caption_of(words)])) == [(0, 1200, ("aaaaaaa bbbbbbb. cc dd ee ff",)),
                                                 (1200, 3700, (long_word,))]


def test_a_zero_length_subtitle_stays_alone_when_joining_would_not_fit():
    # two full 13-character Japanese lines, then an instantaneous character
    words = [(0.0, 0.5, JAPANESE_A), (0.5, 1.0, JAPANESE_B), (1.0, 1.0, "ん")]
    assert shown(build([caption_of(words)], "ja")) == [(0, 1000, (JAPANESE_A, JAPANESE_B)), (1000, 1830, ("ん",))]


def test_a_zero_length_subtitle_stays_alone_when_a_sentence_end_closed_the_one_before():
    words = back_to_back(SENTENCE_TEXT.split(" "))
    words.append((5.0, 5.0, " Um"))
    caption = caption_of(words, start=0.0, end=5.0)
    assert shown(build([caption])) == [(0, 3000, FIRST_LINES), (3000, 3830, ("Um",))]


# -- failures: the whole file is dropped, never a mix ----------------------------------------------------------------


def test_a_caption_with_no_words_is_refused():
    with pytest.raises(ShortLinesError):
        build([(0.0, 1.0, " Hi", [])])


def test_words_that_do_not_join_to_the_captions_text_are_refused():
    with pytest.raises(ShortLinesError):
        build([(0.0, 1.0, " hello there", [(0.0, 0.5, " hello"), (0.5, 1.0, " theer")])])


def test_a_caption_all_at_one_instant_with_no_room_for_a_time_is_refused():
    caption = caption_of([(1.0, 1.0, " Hi")])
    with pytest.raises(ShortLinesError):
        build([caption], audio_end=1.0)


def test_captions_that_overlap_are_refused():
    with pytest.raises(ShortLinesError):
        build([caption_of([(0.0, 2.0, " a")]), caption_of([(1.0, 3.0, " b")])])


def test_speech_after_the_end_of_the_audio_is_refused():
    with pytest.raises(ShortLinesError):
        build([caption_of([(5.0, 6.0, " a")])], audio_end=2.0)


# -- the fixture with the measured video's timings ------------------------------------------------------------------


def fixture_captions():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    captions = [(c["start"], c["end"], c["text"], [(w["start"], w["end"], w["text"]) for w in c["words"]])
                for c in data["captions"]]
    return captions, data["language"], data["audio_end"]


def test_the_measured_videos_timings_with_made_up_words():
    captions, language, audio_end = fixture_captions()
    limit = engine_helper.line_limit(language)
    result = short_lines(captions, language, audio_end)
    assert len(result) > len(captions)  # the point of it all: shorter than the engine's captions
    for number, sub in enumerate(result):
        single = len(sub.lines) == 1 and " " not in sub.lines[0]
        assert 1 <= len(sub.lines) <= 2
        if not single:
            assert all(len(line) <= limit for line in sub.lines), sub
        assert sub.start_ms < sub.end_ms
        if number + 1 < len(result):
            assert sub.end_ms <= result[number + 1].start_ms
    assert result[-1].end_ms <= int(audio_end * 1000)
    # Each subtitle is matched to its source words: the words, joined and cleaned the way the lines are, give the lines
    # joined by one space, or by nothing where the break falls between two words the engine wrote with no space between
    # them ("vvd" and "-kvfyuht"); a separator lost anywhere else matches neither. A subtitle of several words was
    # spoken in 7 s at most.
    position = matched = 0
    for _, _, text, words in captions:
        index = 0
        while index < len(words):
            sub = result[position]
            spaced, unspaced = clean_text(" ".join(sub.lines)), "".join(sub.lines)
            stop = index + 1
            while clean_text("".join(word[2] for word in words[index:stop])) not in (spaced, unspaced):
                stop += 1
                assert stop <= len(words), f"no source words give {spaced!r}"
            taken = words[index:stop]
            if len(taken) > 1:
                matched += 1
                spoken = max(to_ms(word[1]) for word in taken) - min(to_ms(word[0]) for word in taken)
                assert spoken <= 7000, (sub, spoken)
                assert sub.end_ms - sub.start_ms <= 7500, sub
            position += 1
            index = stop
    assert position == len(result) and matched > 100  # the loops met the subtitles they check


def made_up_words(rng, count):
    return ["".join(rng.choice("abcdefghijklmnopqrstuvwxyz") for _ in range(rng.randint(2, 9))) +
            rng.choice(["", "", "", "", "", "", "", ",", ".", "?"]) for _ in range(count)]


def test_fifty_thousand_made_up_words_build_in_well_under_a_second():
    rng = random.Random(7)
    tokens = made_up_words(rng, 50_000)
    captions, clock = [], 0
    for number in range(0, len(tokens), 40):  # captions of forty words, a gap between them
        words = back_to_back(tokens[number:number + 40], clock, 220)
        captions.append(caption_of(words))
        clock += 40 * 220 + 400
    began = time.perf_counter()
    result = short_lines(captions, "en", clock / 1000 + 5)
    many = time.perf_counter() - began
    assert len(result) > len(captions)
    one = caption_of(back_to_back(tokens, 0, 220))  # the same words as one caption of 50,000 words
    began = time.perf_counter()
    result = short_lines([one], "en", 50_000 * 0.22 + 5)
    single = time.perf_counter() - began
    print(f"50,000 words: {many:.3f} s in captions, {single:.3f} s in one caption")
    assert result and many < 2.0 and single < 2.0  # generous: a loaded runner must not fail it


def test_a_fuzz_of_random_captions_never_crashes_and_every_result_holds_its_rules():
    rng = random.Random(11)
    built = refused = 0
    for _ in range(120):
        language = rng.choice(["en", "en", "ja", "zh"])
        limit = engine_helper.line_limit(language)
        captions, clock = [], 0
        for _ in range(rng.randint(1, 6)):
            words, begin = [], clock
            for _ in range(rng.randint(1, 40)):
                token = "".join(rng.choice("abcdefghij") for _ in range(rng.choice([1, 2, 3, 5, 8, 14, 45])))
                token += rng.choice(["", "", "", ",", ".", "?", '."', "。", "、"])
                text = token if language != "en" else " " + token
                if rng.random() < 0.05:
                    text = " " + " " * rng.randint(0, 2)  # a word of white space only
                    token = ""
                length = rng.choice([0, 0, 100, 200, 400, 1500, 4000])
                clock += rng.choice([0, 0, 0, 50, 300, 700, 1200])
                words.append((clock / 1000, (clock + length) / 1000, text))
                clock += length
            if not any(w[2].strip() for w in words):
                continue
            captions.append(caption_of(words, begin / 1000, clock / 1000))
            clock += rng.choice([0, 100, 2000])
        if not captions:
            continue
        try:
            result = short_lines(captions, language, clock / 1000 + rng.choice([0, 0.001, 3.0]))
        except ShortLinesError:
            refused += 1
            continue  # refused: the file is dropped, nothing is written; any other error would fail the test
        built += 1
        for number, sub in enumerate(result):
            assert 1 <= len(sub.lines) <= 2 and sub.start_ms < sub.end_ms
            if len(sub.lines) == 2:
                assert all(len(line) <= limit for line in sub.lines), sub
            elif language == "en" and len(sub.lines[0]) > limit:
                assert " " not in sub.lines[0]
            if number + 1 < len(result):
                assert sub.end_ms <= result[number + 1].start_ms
        position = 0
        for _, _, text, _ in captions:
            wanted = "".join(text.split())
            got = ""
            while len(got) < len(wanted):
                got += "".join("".join(result[position].lines).split())
                position += 1
            assert got == wanted
        assert position == len(result)
    print(f"fuzz: {built} built, {refused} refused")
    assert built >= 30 and refused >= 1  # both outcomes were met, so neither branch went unchecked
