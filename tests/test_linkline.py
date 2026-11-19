import pytest

from study_transcriber.linkline import (
    Command,
    Entry,
    Refusal,
    parse_line,
    tags_from_text,
    topic_tag,
    valid_link,
)


@pytest.mark.parametrize("url", ["https://www.tiktok.com/@a/video/1", "http://x.y/z?a=1&b=2"])
def test_good_links(url): assert valid_link(url)


@pytest.mark.parametrize("url", ["", "www.tiktok.com/x", "ftp://x", "https://x y", "-https://x", "--exec=calc"])
def test_bad_links(url): assert not valid_link(url)


def test_link_alone(): assert parse_line("https://x/1") == Entry("https://x/1", "")
def test_one_word_topic(): assert parse_line("https://x/1 Automation") == Entry("https://x/1", "automation")
def test_many_word_topic_and_spaces(): assert parse_line("  https://x/1   Error   Handling  ") == Entry("https://x/1", "error handling")
def test_topic_like_link_refused(): assert isinstance(parse_line("https://x/1 https://x/2"), Refusal)
def test_topic_like_flag_refused(): assert isinstance(parse_line("https://x/1 --exec"), Refusal)
def test_not_a_link(): assert parse_line("hello there").reason == "not a link"
def test_blank(): assert parse_line("   ") is None
def test_commands(): assert parse_line(" Retry ") == Command("retry")


@pytest.mark.parametrize("topic,tag", [("error handling", "error-handling"), ("2026", "topic-2026"),
    ("c++", "cplusplus"), (".net", "net"), ("c#", "csharp"), ("!!!", "topic-untitled"), ("n8n", "n8n")])
def test_topic_tag(topic, tag): assert topic_tag(topic) == tag


# Extra guards for the allow-list: shapes that must never reach a program argument.
@pytest.mark.parametrize("url", [
    "https://x/1\n", "https://x/1\x00", "https://x/\x1b[0m", "https://x/\u00a0y", "https://x/\u200b",
    "https://x/é", "https:// x", "https://", "http://", "javascript:alert(1)", "file:///c:/x",
    "https://x/" + "a" * 2100,
])
def test_more_bad_links(url): assert not valid_link(url)


def test_scheme_case_is_accepted(): assert valid_link("HTTPS://x/1")


# Unicode case folding must not widen the scheme: U+017F (long s) folds to "s".
@pytest.mark.parametrize("url", ["htt\u017f://x/1", "http\u017f://x/1", "HTTP\u017f://x/1"])
def test_scheme_is_ascii_only(url):
    assert not valid_link(url)
    assert isinstance(parse_line(url), Refusal)
    assert isinstance(parse_line(url + " topic"), Refusal)
def test_tab_separates_topic(): assert parse_line("https://x/1\tAutomation") == Entry("https://x/1", "automation")
def test_dash_inside_topic_is_fine(): assert parse_line("https://x/1 error-handling") == Entry("https://x/1", "error-handling")
def test_topic_with_later_dash_word_is_fine(): assert parse_line("https://x/1 a --b") == Entry("https://x/1", "a --b")
def test_topic_with_link_inside_refused(): assert parse_line("https://x/1 see https://x/2").reason == "the topic looks like a link"
def test_flag_reason(): assert parse_line("https://x/1 --exec").reason == "the topic starts with a dash"
def test_command_with_extra_word_is_not_a_command(): assert parse_line("quit now").reason == "not a link"
def test_other_commands(): assert (parse_line("clear"), parse_line("QUIT")) == (Command("clear"), Command("quit"))
def test_refusal_keeps_the_line(): assert parse_line("  hello there ").text == "hello there"
def test_blank_empty_and_tab(): assert (parse_line(""), parse_line("\t \n")) == (None, None)


def test_tag_is_never_empty_or_all_digits_or_dash_edged():
    for topic in ["", " ", "-", "--a--", "123", "0", "a b", "a  b", "C++", "ÉCOLE", "x/y", "_"]:
        tag = topic_tag(topic)
        assert tag and not tag.isdigit() and not tag.startswith("-") and not tag.endswith("-")
        assert all(c in "abcdefghijklmnopqrstuvwxyz0123456789_/-" for c in tag)


@pytest.mark.parametrize("text,tags", [
    ("", []),
    ("motion", ["motion"]),
    ("Video Editing, Motion", ["video-editing", "motion"]),
    ("  error   handling ,  n8n  ", ["error-handling", "n8n"]),
    ("motion, MOTION, Motion", ["motion"]),
    ("motion,", ["motion"]),
    ("motion,, editing", ["motion", "editing"]),
    (",", []),
    (" , , ", []),
    ("2026, c++, 日本語, !!!", ["topic-2026", "cplusplus", "topic-untitled"]),
])
def test_tags_from_text(text, tags): assert tags_from_text(text) == tags


@pytest.mark.parametrize("line", ["https://x/1 motion, -x", "https://x/1 motion, https://y", "https://x/1 -x, motion",
                                  "https://x/1 motion,-x", "https://x/1 a, b ://c"])
def test_a_flag_or_link_part_refuses_the_line(line): assert isinstance(parse_line(line), Refusal)


def test_part_refusal_reasons():
    assert parse_line("https://x/1 motion, -x").reason == "the topic starts with a dash"
    assert parse_line("https://x/1 motion, https://y").reason == "the topic looks like a link"


def test_comma_parts_are_accepted_and_the_line_keeps_the_raw_text():
    assert parse_line("https://x/1 Motion,  Video   Editing,") == Entry("https://x/1", "motion, video editing,")
    assert parse_line("https://x/1 a, b-c, d --e") == Entry("https://x/1", "a, b-c, d --e")


def test_every_tag_has_the_obsidian_shape_and_is_never_all_digits():
    """The note check refuses a tag outside ``[A-Za-z0-9_/-]`` or made only of digits; whatever is typed, none is
    made."""
    import random
    import re

    rng = random.Random(7)
    alphabet = list("abcZ019 -_/+#.,é日٣²٠İß‍!?:") + ["2026", "c++", "c#", ", ", " , ", "--", "/"]
    for _ in range(20000):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 20)))
        tags = tags_from_text(text)
        assert len(tags) == len(set(tags))
        for tag in tags:
            assert re.fullmatch(r"[A-Za-z0-9_/-]+", tag) and not tag.isdigit(), (text, tag)


def test_fuzz_accepted_links_are_safe_and_fast():
    """Random lines: whatever passes is printable ASCII, has no whitespace and does not start with a dash.
    The slowest check must stay well under a second (no hang-prone pattern)."""
    import random
    import time

    rng = random.Random(20261031)
    alphabet = list("abcXYZ019-._~:/?#[]@!$&'()*+,;=% \t\n\r\x00\x1b\u00a0\u200bé") + ["http://", "https://", "--", "://"]
    slowest = 0.0
    accepted = 0
    for _ in range(20000):
        line = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 40)))
        if rng.random() < 0.5:
            line = rng.choice(["http://", "https://"]) + line
        start = time.perf_counter()
        result = parse_line(line)
        slowest = max(slowest, time.perf_counter() - start)
        if isinstance(result, Entry):
            accepted += 1
            assert valid_link(result.url)
            assert result.url.isascii() and result.url.isprintable() and not any(c.isspace() for c in result.url)
            assert not result.url.startswith("-")
            assert not result.topic.startswith("-") and "://" not in result.topic
    assert accepted > 100  # the generator does produce passing lines, so the checks above ran
    # Long inputs, including the worst case for a backtracking pattern.
    for line in ["https://" + "a" * 100000, "https://" + "a/" * 50000 + " ", "https://x " + "-" * 100000,
                 "http://" + "\x21" * 5000 + "\n", " " * 100000 + "https://x"]:
        start = time.perf_counter()
        parse_line(line)
        slowest = max(slowest, time.perf_counter() - start)
    assert slowest < 1.0, f"slowest parse_line took {slowest:.3f}s"


# ---- typed remove N, retry N, clear N (Task 7) ------------------------------------------------------------------

@pytest.mark.parametrize("text, expected", [
    ("remove 3", Command("remove", 3)),
    ("retry 1", Command("retry", 1)),
    ("clear 12", Command("clear", 12)),
    ("REMOVE 7", Command("remove", 7)),
    ("Retry   25", Command("retry", 25)),  # one space or more
    ("  clear 9999  ", Command("clear", 9999)),
    ("remove 1", Command("remove", 1)),
])
def test_typed_number_commands(text, expected):
    assert parse_line(text) == expected


def test_bare_commands_keep_no_number():
    assert parse_line("retry") == Command("retry") and parse_line("retry").number is None
    assert parse_line("CLEAR") == Command("clear", None)
    assert parse_line("quit") == Command("quit", None)


@pytest.mark.parametrize("text", ["remove", "REMOVE", "  remove  "])
def test_remove_alone_says_to_type_the_number(text):
    assert parse_line(text) == Refusal(text.strip(), "type remove and the number shown beside the link")


@pytest.mark.parametrize("text", [
    "remove 0", "remove 00", "remove 05", "remove 10000", "remove 99999", "remove -1", "remove +1", "remove 1.5",
    "remove 1e3", "remove abc", "remove 1 2", "remove two", "remove ٣", "remove ①", "remove １",
    "remove  1", "remove 1 2", "remove https://x/1",
])
def test_a_number_that_is_not_plain_digits_in_range_is_refused(text):
    result = parse_line(text)
    assert isinstance(result, Refusal)
    assert result.reason == "type remove and the number shown beside the link"


def test_retry_and_clear_refusals_name_their_own_command():
    assert parse_line("retry x").reason == "type retry and the number shown beside the link"
    assert parse_line("clear 0").reason == "type clear and the number shown beside the link"


@pytest.mark.parametrize("text", ["removed 3", "remove3", "removing 3", "retryx", "remove\t3"])
def test_only_the_whole_word_and_spaces_make_a_command(text):
    result = parse_line(text)
    assert isinstance(result, Refusal) and result.reason == "not a link"


def test_numbered_commands_match_an_independent_rule_for_many_inputs():
    """Whatever follows ``remove``: a command only for plain ASCII digits 1 to 9999 without a leading zero. Checked
    against a rule written separately, over many generated inputs, so a pattern that drifted would show."""
    import random
    import time

    rng = random.Random(77)
    alphabet = list("0123456789 ") + list("-+.eE_x٣①１² \t,") + ["99", "000", "10000"]
    accepted = refused = 0
    slowest = 0.0
    for _ in range(20000):
        argument = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 8)))
        command = rng.choice(["remove", "RETRY", "Clear"])
        text = command + " " + argument
        start = time.perf_counter()
        result = parse_line(text)
        slowest = max(slowest, time.perf_counter() - start)
        # The independent rule: after the command and its spaces, only 1 to 4 ASCII digits, not starting with 0.
        rest = text.strip()[len(command):].lstrip(" ")
        wanted = rest.isascii() and rest.isdigit() and rest[0] != "0" and len(rest) <= 4
        if wanted:
            accepted += 1
            assert result == Command(command.lower(), int(rest)), text
        else:
            refused += 1
            assert not (isinstance(result, Command) and result.number is not None), text
    assert accepted > 100 and refused > 100  # both sides were really exercised
    assert slowest < 0.5, slowest
    for text in ["remove " + "9" * 100000, "remove " + " " * 100000 + "1", "retry " + "a b " * 30000]:
        start = time.perf_counter()
        parse_line(text)
        assert time.perf_counter() - start < 0.5


@pytest.mark.parametrize("text, topic", [
    ("https://x/1 again", ""), ("https://x/1 AGAIN", ""), ("https://x/1  again  motion, n8n", "motion, n8n"),
    ("https://x/1\tagain\tai", "ai"),
])
def test_again_after_the_link_marks_the_entry(text, topic):
    assert parse_line(text) == Entry("https://x/1", topic, again=True)


@pytest.mark.parametrize("text, topic", [
    ("https://x/1 again-and-again", "again-and-again"), ("https://x/1 motion again", "motion again"),
    ("https://x/1 agains", "agains"), ("https://x/1", ""),
])
def test_again_only_counts_as_the_whole_word_right_after_the_link(text, topic):
    assert parse_line(text) == Entry("https://x/1", topic)


def test_again_then_a_bad_topic_is_still_refused():
    assert parse_line("https://x/1 again -x") == Refusal("https://x/1 again -x", "the topic starts with a dash")
