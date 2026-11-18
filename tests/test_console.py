import random
import unicodedata

import pytest

from study_transcriber.console import LineEditor, Progress, render
from study_transcriber.line import Item, Snapshot


def make_item(id, url, state="waiting", step="", message="", topic=""):
    return Item(id=id, url=url, topic=topic, state=state, step=step, message=message,
                run_dir=None, audio=None, attempts=0, interrupted=0)


@pytest.fixture
def snapshot_with_one_of_each():
    return Snapshot(
        done=1,
        current=make_item(2, "https://cur.example/v", "in_progress", "transcribe"),
        waiting=[make_item(3, "https://wait.example/v", topic="python")],
        failed=[make_item(4, "https://bad.example/v", "failed", "download", "no sound found")],
    )


def as_utf16_units(text):
    """The characters as msvcrt.getwch() hands them out: one UTF-16 code unit at a time."""
    raw = text.encode("utf-16-le")
    return "".join(chr(int.from_bytes(raw[i:i + 2], "little")) for i in range(0, len(raw), 2))


def feed_all(ed, text):
    return [x for c in text for x in ed.feed(c)]


def test_typed_line_completes_on_enter():
    ed = LineEditor(); assert [x for c in "abc\r" for x in ed.feed(c)] == ["abc"] and ed.buffer == ""
def test_backspace(): ed = LineEditor(); [ed.feed(c) for c in "ab\b"]; assert ed.buffer == "a"
def test_paste_of_three_lines_with_crlf():
    ed = LineEditor(); out = [x for c in "l1\r\nl2\r\nl3\r" for x in ed.feed(c)]; assert out == ["l1", "l2", "l3"]
def test_special_key_prefix_swallowed():
    ed = LineEditor(); [ed.feed(c) for c in "a\xe0Kb"]; assert ed.buffer == "ab"   # arrow key = prefix + code
def test_other_controls_ignored(): ed = LineEditor(); [ed.feed(c) for c in "a\x07\tb"]; assert ed.buffer == "a b"


def test_a_grave_followed_by_text_stays_text():
    ed = LineEditor(); feed_all(ed, "caf\xe0 bar"); assert ed.buffer == "caf\xe0 bar"


def test_a_grave_followed_by_a_letter_that_is_not_a_scan_code_stays_text():
    ed = LineEditor(); feed_all(ed, "\xe0a\xe0z"); assert ed.buffer == "\xe0a\xe0z"


def test_a_grave_at_the_end_of_a_line_does_not_swallow_enter():
    ed = LineEditor()
    assert feed_all(ed, "https://a caf\xe0\rhttps://b\r") == ["https://a caf\xe0", "https://b"]


def test_a_grave_shows_in_the_buffer_at_once():
    ed = LineEditor(); ed.feed("a"); ed.feed("\xe0"); assert ed.buffer == "a\xe0"


def test_a_grave_before_lf_does_not_swallow_it():
    assert feed_all(LineEditor(), "x\xe0\ny\n") == ["x\xe0", "y"]


@pytest.mark.parametrize("prefix", ["\x00", "\xe0"])
@pytest.mark.parametrize("code", list("GHIKMOPQRS;<=>?@ABCD") + ["\x85", "\x86"])
def test_navigation_and_function_keys_are_swallowed(prefix, code):
    ed = LineEditor(); feed_all(ed, "a" + prefix + code + "b"); assert ed.buffer == "ab"


# The codes getwch sends after a prefix, written out from the PC scan-code table (not from the code).
PLAIN_NAV = list("GHIKMOPQRS")                        # Home Up PgUp Left Right End Down PgDn Ins Del
F1_TO_F10 = list(";<=>?@ABCD")
F11_F12 = ["\x85", "\x86"]
CTRL_NAV = list("stuvw") + ["\x84", "\x8d", "\x91", "\x92", "\x93"]
MODIFIED_F1_TO_F10 = [chr(c) for c in range(0x54, 0x72)]       # Shift, Ctrl, Alt + F1 to F10
MODIFIED_F11_F12 = [chr(c) for c in range(0x87, 0x8D)]         # Shift, Ctrl, Alt + F11, F12
ALT_NAV = [chr(c) for c in range(0x97, 0xA4)]
# "\xe0" is also a typed a-grave, so it gets only the codes its keys send; the F-keys with a modifier
# are letters and signs, which would eat real text, so they are "\x00" only.
CODES_AFTER = {
    "\x00": set(PLAIN_NAV + F1_TO_F10 + F11_F12 + CTRL_NAV + MODIFIED_F1_TO_F10 + MODIFIED_F11_F12 + ALT_NAV),
    "\xe0": set(PLAIN_NAV + F1_TO_F10 + F11_F12 + CTRL_NAV + MODIFIED_F11_F12),
}


@pytest.mark.parametrize("prefix", ["\x00", "\xe0"])
@pytest.mark.parametrize("code", CTRL_NAV + MODIFIED_F11_F12)
def test_modified_navigation_and_f11_f12_are_swallowed_after_either_prefix(prefix, code):
    ed = LineEditor(); feed_all(ed, "a" + prefix + code + "b"); assert ed.buffer == "ab"


@pytest.mark.parametrize("code", MODIFIED_F1_TO_F10 + ALT_NAV)
def test_modified_f_keys_and_alt_navigation_are_swallowed_after_nul(code):
    ed = LineEditor(); feed_all(ed, "a\x00" + code + "b"); assert ed.buffer == "ab"


def test_exactly_the_listed_codes_are_swallowed_after_a_grave():
    # Every character 0 to 255 after "\xe0" is tried; only the listed codes may make the a-grave vanish.
    swallowed = set()
    for n in range(256):
        ch = chr(n)
        if ch in "\r\n\b\x7f\t":
            continue  # Enter, Backspace and Tab have their own tests
        ed = LineEditor(); feed_all(ed, "x\xe0" + ch)
        if ed.buffer == "x":
            swallowed.add(ch)
    assert swallowed == CODES_AFTER["\xe0"]


def test_exactly_the_listed_codes_are_swallowed_after_nul():
    # A NUL is never typed text and is dropped either way, so only a printable code shows the difference
    # (a code that prints nothing leaves the same buffer swallowed or not).
    swallowed = set()
    for n in range(256):
        ch = chr(n)
        if ch.isprintable():
            ed = LineEditor(); feed_all(ed, "x\x00" + ch)
            if ed.buffer == "x":
                swallowed.add(ch)
    assert swallowed == {c for c in CODES_AFTER["\x00"] if c.isprintable()}


@pytest.mark.parametrize("prefix", ["\x00", "\xe0"])
def test_enter_after_either_prefix_still_ends_the_line(prefix):
    keep = "\xe0" if prefix == "\xe0" else ""
    assert feed_all(LineEditor(), "ab" + prefix + "\rcd" + prefix + "\n") == ["ab" + keep, "cd" + keep]
    assert feed_all(LineEditor(), "ab" + prefix + "\r\ncd\r") == ["ab" + keep, "cd"]


@pytest.mark.parametrize("prefix", ["\x00", "\xe0"])
@pytest.mark.parametrize("key", ["\b", "\x7f", "\t"])
def test_backspace_and_tab_after_either_prefix_still_work(prefix, key):
    ed = LineEditor(); feed_all(ed, "ab" + prefix + key + "c")
    keep = "\xe0" if prefix == "\xe0" else ""
    # for "\xe0" the a-grave was already in the buffer, so Backspace removes it and Tab follows it
    expected = {"\b": "ab" if prefix == "\xe0" else "a", "\x7f": "ab" if prefix == "\xe0" else "a",
                "\t": "ab" + keep + " "}[key] + "c"
    assert ed.buffer == expected


def test_enter_backspace_and_tab_are_in_no_code_list():
    for codes in CODES_AFTER.values():
        assert not codes & set("\r\n\b\x7f\t")


@pytest.mark.parametrize("letter", [c for c in "abcdefghijklmnopqrstuvwxyz0123456789 .,-" if c not in CODES_AFTER["\xe0"]])
def test_a_grave_followed_by_ordinary_text_is_kept(letter):
    ed = LineEditor(); feed_all(ed, "x\xe0" + letter); assert ed.buffer == "x\xe0" + letter


@pytest.mark.parametrize("prefix", ["\x00", "\xe0"])
def test_a_modified_key_leaves_no_trace_and_the_next_line_is_unaffected(prefix):
    assert feed_all(LineEditor(), "ab" + prefix + "s" + "cd" + prefix + "\x93\ref\r") == ["abcd", "ef"]


def test_nul_prefix_before_text_is_dropped_but_not_the_text():
    ed = LineEditor(); feed_all(ed, "a\x00zb"); assert ed.buffer == "azb"


def test_nul_prefix_never_swallows_enter():
    assert feed_all(LineEditor(), "a\x00\rb\r") == ["a", "b"]


def test_emoji_arriving_as_two_surrogate_units_is_kept():
    ed = LineEditor(); feed_all(ed, as_utf16_units("a\U0001f600b")); assert ed.buffer == "a\U0001f600b"
    assert len(as_utf16_units("\U0001f600")) == 2


def test_surrogate_pair_in_a_pasted_link_line_comes_out_whole():
    assert feed_all(LineEditor(), as_utf16_units("t \U0001f600\r")) == ["t \U0001f600"]


def test_lone_surrogates_are_dropped_without_eating_the_next_character():
    ed = LineEditor(); feed_all(ed, "a\ud83db\ude00c"); assert ed.buffer == "abc"


def test_high_surrogate_before_enter_is_dropped_and_enter_still_completes():
    assert feed_all(LineEditor(), "a\ud83d\r") == ["a"]


def test_lone_newline_also_completes_a_line():
    assert feed_all(LineEditor(), "a\nb\n") == ["a", "b"]


def test_backspace_on_empty_buffer_is_harmless():
    ed = LineEditor(); ed.feed("\b"); assert ed.buffer == ""


def test_escape_and_c1_controls_never_reach_the_buffer():
    ed = LineEditor(); feed_all(ed, "a\x1b[31m\x9bb\x7fc")
    assert all(c.isprintable() for c in ed.buffer)
    assert "\x1b" not in ed.buffer and "\x9b" not in ed.buffer


def test_editor_buffer_is_always_printable_for_random_input():
    rng = random.Random(7)
    ed = LineEditor()
    for _ in range(20000):
        ed.feed(chr(rng.choice([rng.randrange(0, 0x300), rng.randrange(0, 0x110000)])))
        assert all(c.isprintable() for c in ed.buffer)


def test_render_lists_states(snapshot_with_one_of_each):
    out = render(snapshot_with_one_of_each, Progress("transcribe", 0, 600), [], "https://x", now=10, width=100)
    assert "Done: 1" in out and "  transcribe, 0:10, getting ready" in out
    assert "Waiting: 1" in out and "Failed" in out and out.rstrip().endswith("> https://x")


def test_render_shows_the_failed_step_and_message(snapshot_with_one_of_each):
    out = render(snapshot_with_one_of_each, None, [], "", now=0, width=100)
    assert "download" in out and "no sound found" in out and "https://bad.example/v" in out


def test_render_download_has_no_estimate(snapshot_with_one_of_each):
    out = render(snapshot_with_one_of_each, Progress("download", 0, 600), [], "", now=5, width=100)
    assert "download" in out and "0:05" in out and "left" not in out and "almost done" not in out


def test_render_download_shows_the_megabytes_so_far(snapshot_with_one_of_each):
    out = render(snapshot_with_one_of_each, Progress("download", 0, None, 3_400_000), [], "", now=12, width=100)
    assert "  download, 0:12, 3.4 MB so far" in out and "left" not in out
    for count, shown in [(0, "0.0 MB so far"), (49_999, "0.0 MB so far"), (1_260_000, "1.3 MB so far"),
                         (2_000_000_000, "2000.0 MB so far")]:
        out = render(snapshot_with_one_of_each, Progress("download", 0, 600, count), [], "", now=5, width=100)
        assert f"  download, 0:05, {shown}" in out, count


def test_render_shows_no_megabytes_without_a_count_or_outside_a_download(snapshot_with_one_of_each):
    for progress in (Progress("download", 0, 600), Progress("download", 0, 600, None),
                     Progress("transcribe", 0, 600, 3_400_000)):
        assert "MB" not in render(snapshot_with_one_of_each, progress, [], "", now=5, width=100)


def test_render_shows_how_far_through_the_video_the_engine_says_it_is(snapshot_with_one_of_each):
    out = render(snapshot_with_one_of_each, Progress("transcribe", 0, 886, None, 563.4, 886.9), [], "", now=43, width=100)
    assert "  transcribe, 0:43, at 9:23 of 14:46" in out


def test_render_says_getting_ready_until_the_first_line_has_come(snapshot_with_one_of_each):
    for progress in (Progress("transcribe", 0, 886), Progress("transcribe", 0, None), Progress("transcribe", 0, 886, None)):
        out = render(snapshot_with_one_of_each, progress, [], "", now=8, width=100)
        assert "  transcribe, 0:08, getting ready" in out and " at " not in out


def test_render_shows_a_first_position_of_zero_as_a_position(snapshot_with_one_of_each):
    out = render(snapshot_with_one_of_each, Progress("transcribe", 0, None, None, 0.0, 120.0), [], "", now=8, width=100)
    assert "  transcribe, 0:08, at 0:00 of 2:00" in out and "getting ready" not in out


@pytest.mark.parametrize("at, of, shown", [
    (3723, 14400, "at 1:02:03 of 4:00:00"), (59.99, 60, "at 0:59 of 1:00"), (10, 0, "at 0:10"), (10, 0.0, "at 0:10"),
    (14400, 15000.5, "at 4:00:00 of 4:10:00"),
])
def test_render_formats_the_position_like_the_clock(snapshot_with_one_of_each, at, of, shown):
    out = render(snapshot_with_one_of_each, Progress("transcribe", 0, None, None, at, of), [], "", now=5, width=100)
    assert f"  transcribe, 0:05, {shown}" in out  # an unknown length shows the position alone


def test_render_shows_no_position_outside_a_transcription(snapshot_with_one_of_each):
    for step in ("download", "check", "write"):
        out = render(snapshot_with_one_of_each, Progress(step, 0, None, None, 5.0, 10.0), [], "", now=5, width=100)
        assert " at 0:05" not in out and "getting ready" not in out


def test_the_estimate_and_its_wording_are_gone(snapshot_with_one_of_each):
    import study_transcriber.console as console

    assert not hasattr(console, "estimate_left") and not hasattr(console, "_left_text")
    assert not hasattr(console, "_ESTIMATE_SPEED")
    for now in (0, 5, 500, 5000):
        out = render(snapshot_with_one_of_each, Progress("transcribe", 0, 600), [], "", now=now, width=100)
        assert "left" not in out and "almost done" not in out and "about" not in out


def test_render_with_nothing_in_progress():
    out = render(Snapshot(0, None, [], []), None, [], "", now=0, width=80)
    assert "Done: 0" in out and "Waiting: 0" in out and out.rstrip().endswith(">")


def test_render_shows_messages_above_the_prompt(snapshot_with_one_of_each):
    out = render(snapshot_with_one_of_each, None, ["Added https://a", "Refused: nope"], "t", now=0, width=100)
    assert out.index("Added https://a") < out.index("Refused: nope") < out.rindex("> t")


def test_render_cuts_long_lines_to_width():
    link = "https://example.com/" + "a" * 280
    snap = Snapshot(0, None, [make_item(1, link)], [make_item(2, link, "failed", "download", "x")])
    out = render(snap, None, ["Added " + link], "", now=0, width=60)
    lines = out.split("\n")
    assert all(len(line) <= 60 for line in lines)
    cut = [line for line in lines if link[:30] in line]
    assert len(cut) == 3 and all(len(line) == 60 and line.endswith("...") for line in cut)


def test_render_long_buffer_shows_its_end_so_the_typing_is_visible():
    out = render(Snapshot(0, None, [], []), None, [], "x" * 200 + "END", now=0, width=40)
    last = out.rstrip("\n").split("\n")[-1]
    assert len(last) <= 40 and last.endswith("END") and last.startswith("> ...")


def test_render_lists_only_a_few_waiting_links():
    snap = Snapshot(0, None, [make_item(i, f"https://w/{i}") for i in range(1, 21)], [])
    out = render(snap, None, [], "", now=0, width=100)
    assert "Waiting: 20" in out and "https://w/1" in out and "https://w/20" not in out and "more" in out
    assert len(out.split("\n")) < 24


def test_render_never_echoes_control_characters():
    evil = "https://a\x1b[2Jb\x9b31m\x07\r"
    snap = Snapshot(0, make_item(1, evil, "in_progress", "dow\x1bnload"),
                    [make_item(2, evil, topic="t\x1b]0;x\x07")], [make_item(3, evil, "failed", "x", "m\x1b[H")])
    out = render(snap, Progress("tran\x1bscribe", 0, 60), [evil], "typed\x1b[31m", now=1, width=200)
    assert [c for c in out if unicodedata.category(c) == "Cc" and c != "\n"] == []


def test_render_never_echoes_control_characters_for_random_text():
    rng = random.Random(11)
    for _ in range(300):
        junk = "".join(chr(rng.randrange(0, 0x200)) for _ in range(rng.randrange(0, 80)))
        snap = Snapshot(0, None, [make_item(1, junk, topic=junk)], [])
        out = render(snap, None, [junk], junk, now=0, width=rng.randrange(1, 120))
        assert [c for c in out if unicodedata.category(c) == "Cc" and c != "\n"] == []


def test_the_backup_notice_is_one_line_above_the_messages_and_nothing_without_it(snapshot_with_one_of_each):
    plain = render(snapshot_with_one_of_each, None, ["Filed x"], "", now=0, width=100)
    noted = render(snapshot_with_one_of_each, None, ["Filed x"], "", now=0, width=100,
                   notice="backup pending: 2 commits")
    assert "backup pending" not in plain
    assert noted.splitlines() == [*plain.splitlines()[:-2], "backup pending: 2 commits", "Filed x", "> "]
