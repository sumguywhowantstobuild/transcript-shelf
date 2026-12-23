"""The note: front matter, escaping, safe links and the file name. Strangers' text goes through all of them."""

import random
import re
import time
from datetime import date
from urllib.parse import unquote

import pytest
import yaml

from transcript_shelf import rules
from transcript_shelf.checker import check_note
from transcript_shelf.download import VideoInfo
from transcript_shelf.linkline import tags_from_text
from transcript_shelf.note import (
    escape_body, note_rel, render_article_note, render_note, render_post_note, safe_url, slug, yaml_text,
)
from transcript_shelf.paragraphs import Paragraph
from transcript_shelf.repo import _front_matter_value
from transcript_shelf.xarticle import Article, Piece
from transcript_shelf.xpost import XPost, post_title

TODAY = date(2026, 10, 29)
HOSTILE = "![p](https://e.invalid/p.png) [l](https://x) <img src=x> # h | t `c` %%hidden%% $x$"
HOSTILE_TITLES = ['a: b', 'say "hi"', "back\\slash", "line\nbreak", "nul\x00x", "emoji 🎬🔥", " sep", ""]
ESCAPED = set("\\`*_[]()#!|~=$%^")
ENTITIES = {"&": "&amp;", "<": "&lt;", ">": "&gt;"}
URL_ENCODED = set("()<>[]!\"'\\`")


def make_info(**changes) -> VideoInfo:
    fields = dict(
        platform="tiktok",
        video_id="7696244076152229151",
        title="How to X",
        creator="Some Creator",
        duration_seconds=64,
        page_url="https://www.tiktok.com/@c/video/7696244076152229151",
        is_live=False,
    )
    fields.update(changes)
    return VideoInfo(**fields)


def render(info=None, tags=(), paragraphs=(Paragraph(0.0, "hello there"),), pasted="https://vm.tiktok.com/abc/"):
    return render_note(info or make_info(), list(tags), list(paragraphs), TODAY, pasted)


def split_note(text: str):
    """The parsed front matter and the body. Every front matter value is one line, so the first
    closing line is the real one."""
    assert text.startswith("---\n")
    head, closing, body = text[4:].partition("\n---\n")
    assert closing
    return yaml.safe_load(head), head, body


def body_lines(text: str) -> list[str]:
    """Body lines the way Markdown and Python's own line splitting see them (so \\u2028 or \\x85 would show)."""
    return split_note(text)[2].splitlines()


def unescape(text: str) -> str:
    """Undo ``escape_body``, refusing anything it should have escaped."""
    out = []
    i = 0
    while i < len(text):
        char = text[i]
        if char == "\\":
            assert i + 1 < len(text) and text[i + 1] in ESCAPED | set("-+."), f"dangling or unknown escape in {text!r}"
            out.append(text[i + 1])
            i += 2
        elif char == "&":
            entity = next((e for e in ENTITIES.values() if text.startswith(e, i)), None)
            assert entity, f"raw & in {text!r}"
            out.append(next(k for k, v in ENTITIES.items() if v == entity))
            i += len(entity)
        else:
            assert char not in ESCAPED | {"<", ">"}, f"unescaped {char!r} in {text!r}"
            out.append(char)
            i += 1
    return "".join(out)


def kept(char: str) -> bool:
    """Independent statement of what YAML (PyYAML) accepts in a text file."""
    cp = ord(char)
    return 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xD7FF or 0xE000 <= cp <= 0xFFFD or cp >= 0x10000


def cleaned(text: str) -> str:
    """Independent oracle for the cleaning: line breaks and tabs are spaces, other unwanted characters go,
    runs of whitespace become one space, ends are trimmed."""
    spaced = "".join(" " if c in "\t\n\x0b\x0c\r\x85  " else c for c in text)
    return " ".join("".join(c for c in spaced if kept(c)).split())


# --- front matter ---------------------------------------------------------------------------------------------


def test_front_matter_parses_back():
    meta, head, _ = split_note(render(tags=["motion", "video-editing"]))
    assert meta == {
        "type": "transcript",
        "tags": ["motion", "video-editing"],
        "summary": "How to X",
        "updated": TODAY,
        "platform": "tiktok",
        "url": "https://www.tiktok.com/@c/video/7696244076152229151",
        "title": "How to X",
        "creator": "Some Creator",
        "video_id": "7696244076152229151",
        "duration_seconds": 64,
        "transcribed": TODAY,
        "review": "new",
    }
    assert list(meta) == [
        "type", "tags", "summary", "updated", "platform", "url", "title", "creator", "video_id",
        "duration_seconds", "transcribed", "review",
    ]  # fmt: skip
    assert "topic" not in meta
    assert isinstance(meta["video_id"], str)  # an all-digit id stays text
    assert rules.check(meta) == []


@pytest.mark.parametrize("title", HOSTILE_TITLES)
def test_hostile_titles(title):
    note = render(make_info(title=title))
    meta, head, body = split_note(note)
    assert rules.check(meta) == []
    expected = cleaned(title) or "(untitled)"
    assert meta["title"] == expected
    assert meta["summary"] == expected
    assert len(head.splitlines()) == 12  # one line per field: no value spilled onto another line
    assert all(kept(c) or c == "\n" for c in note)
    assert not [c for c in meta["title"] if ord(c) < 0x20 or c in "\x7f\x85  "]
    heading, blank, source, *_ = body.splitlines()
    assert heading.startswith("# ") and blank == "" and source.startswith("Source: ")


def test_missing_creator_and_duration():
    meta, _, _ = split_note(render(make_info(creator="", duration_seconds=None)))
    assert (meta["creator"], meta["duration_seconds"]) == ("(unknown)", 0)
    assert rules.check(meta) == []


def test_missing_video_id_text_gets_a_placeholder():
    meta, _, _ = split_note(render(make_info(video_id="\x00")))
    assert meta["video_id"] == "(unknown)"
    assert rules.check(meta) == []


def test_tags_hold_subjects_only():
    meta, head, _ = split_note(render(tags=["video-editing", "motion"]))
    assert 'tags: ["video-editing", "motion"]' in head.splitlines()
    assert meta["tags"] == ["video-editing", "motion"]
    assert "transcript" not in meta["tags"] and "tiktok" not in meta["tags"]


def test_no_tags_written_as_empty_list():
    meta, head, _ = split_note(render(tags=[]))
    assert "tags: []" in head.splitlines()
    assert meta["tags"] == []
    assert rules.check(meta) == []


def test_url_is_page_link_from_ytdlp():
    info = make_info(platform="youtube", video_id="abc", page_url="https://www.youtube.com/watch?v=abc")
    note = render(info, pasted="https://youtu.be/abc?si=x")
    meta, _, body = split_note(note)
    assert meta["url"] == "https://www.youtube.com/watch?v=abc"
    assert "Source: <https://www.youtube.com/watch?v=abc>" in body.splitlines()
    assert "youtu.be" not in note


def test_note_url_is_clean():
    info = make_info(platform="instagram", video_id="DRk3xYzAbCd", page_url="https://www.instagram.com/reel/DRk3xYzAbCd/?rpxt=7a3f9c#x")
    note = render(info, pasted="https://www.instagram.com/reel/DRk3xYzAbCd/?rpxt=7a3f9c")
    meta, _, body = split_note(note)
    assert meta["url"] == "https://www.instagram.com/reel/DRk3xYzAbCd/"
    assert "Source: <https://www.instagram.com/reel/DRk3xYzAbCd/>" in body.splitlines()
    assert "rpxt" not in note
    assert rules.check(meta) == []


def test_note_url_keeps_what_addresses_the_video():
    info = make_info(platform="youtube", video_id="abc", page_url="https://www.youtube.com/watch?v=abc&si=zz&t=5")
    meta, _, body = split_note(render(info))
    assert meta["url"] == "https://www.youtube.com/watch?v=abc"
    other = make_info(platform="other", page_url="https://v.example/play?id=3&utm=x#frag")
    meta, _, body = split_note(render(other))
    assert meta["url"] == "https://v.example/play?id=3&utm=x"  # an unknown site: only the fragment goes


def test_the_pasted_link_that_stands_in_is_cleaned_too():
    info = make_info(page_url="", platform="tiktok")
    meta, _, body = split_note(render(info, pasted="https://www.tiktok.com/@c/video/1?is_from_webapp=1&sender_device=pc"))
    assert meta["url"] == "https://www.tiktok.com/@c/video/1"
    assert "Source: <https://www.tiktok.com/@c/video/1>" in body.splitlines()


def test_cleaning_happens_before_the_address_is_made_safe():
    # the kept parameter's own percent-encoding survives, and what safe_url must encode is still encoded
    info = make_info(platform="youtube", video_id="a", page_url="https://www.youtube.com/watch?x=1&v=a%20b)(c")
    note = render(info)
    meta, _, body = split_note(note)
    assert meta["url"] == "https://www.youtube.com/watch?v=a%20b%29%28c"
    assert "Source: <https://www.youtube.com/watch?v=a%20b%29%28c>" in body.splitlines()


def test_pasted_link_is_used_when_page_url_is_not_http():
    info = make_info(page_url="ftp://elsewhere/x")
    meta, _, body = split_note(render(info, pasted="https://vm.tiktok.com/abc/"))
    assert meta["url"] == "https://vm.tiktok.com/abc/"
    assert "Source: <https://vm.tiktok.com/abc/>" in body.splitlines()


def test_pasted_link_cannot_add_an_image():
    info = make_info(page_url="")
    note = render(info, pasted="https://x/a)![p](https://t.example/p.png)")
    meta, _, body = split_note(note)
    source = [line for line in body.splitlines() if line.startswith("Source:")]
    assert source == ["Source: <https://x/a%29%21%5Bp%5D%28https://t.example/p.png%29>"]
    assert "![" not in note and "](" not in note
    assert meta["url"] == source[0][len("Source: <") : -1]
    assert rules.check(meta) == []


def test_a_page_link_cannot_add_an_image_either():
    info = make_info(page_url='https://x/a)![p](https://t.example/p.png)">')
    note = render(info)
    assert "![" not in note and "](" not in note and '">' not in note


# --- body -----------------------------------------------------------------------------------------------------


def test_body_escapes_markdown():
    note = render(paragraphs=[Paragraph(0.0, HOSTILE)])
    body = split_note(note)[2]
    assert "![" not in body and "](" not in body and "<img" not in body
    assert not re.search(r"(?<!\\)%%", body)
    line = [x for x in body.splitlines() if x.startswith("[0:00] ")][0]
    assert unescape(line[len("[0:00] ") :]) == HOSTILE  # the visible words are all there


def test_heading_title_escaped():
    note = render(make_info(title=HOSTILE))
    heading = split_note(note)[2].splitlines()[0]
    assert heading.startswith("# ")
    assert "![" not in heading and "](" not in heading and "<img" not in heading
    assert unescape(heading[2:]) == HOSTILE
    assert split_note(note)[0]["title"] == HOSTILE  # the front matter keeps the text as it is (quoted)


@pytest.mark.parametrize("text,escaped", [("- a", "\\- a"), ("+ a", "\\+ a"), ("1. a", "1\\. a"), ("22. a", "22\\. a")])
def test_leading_list_markers_escaped(text, escaped):
    assert escape_body(text) == escaped
    body = split_note(render(paragraphs=[Paragraph(0.0, text)]))[2]
    assert f"[0:00] {escaped}" in body.splitlines()


@pytest.mark.parametrize("text", ["see this ^abc", "^abc", "a ^abc-123", "x ^ABC", "line ^block-id", "two ^a ^b"])
def test_a_trailing_caret_marker_stays_literal_text_not_an_obsidian_block_id(text):
    escaped = escape_body(text)
    assert "\\^" in escaped and not re.search(r"(?<!\\)\^", escaped)  # no caret is left bare
    assert unescape(escaped) == text
    # in a note body, for a caption line and for a post's lines and a video's lead alike
    assert f"[0:00] {escaped}" in body_lines(render(paragraphs=[Paragraph(0.0, text)]))
    assert escaped in body_lines(render_post(make_post(text=text)))
    assert escaped in body_lines(render_lead(text))


def test_a_marker_after_a_line_break_cannot_start_a_line():
    # Line breaks become spaces, so there is only one line start: the text's own.
    assert escape_body("a\n- b\n# c\n> d\n1. e") == "a - b \\# c &gt; d 1. e"
    assert escape_body("\n\n- b") == "\\- b"


def test_youtube_times_are_links_others_plain():
    paragraphs = [Paragraph(0.0, "first"), Paragraph(64.0, "second")]
    info = make_info(platform="youtube", video_id="abc_DEF-123", page_url="https://www.youtube.com/watch?v=abc_DEF-123")
    lines = body_lines(render(info, paragraphs=paragraphs, pasted="https://youtu.be/abc_DEF-123"))
    assert "[\\[1:04\\]](https://www.youtube.com/watch?v=abc_DEF-123&t=64s) second" in lines
    assert "[\\[0:00\\]](https://www.youtube.com/watch?v=abc_DEF-123&t=0s) first" in lines
    other = body_lines(render(make_info(), paragraphs=paragraphs))
    assert "[1:04] second" in other and "[0:00] first" in other
    assert not [line for line in other if "](" in line]


def test_youtube_time_link_id_cannot_break_out():
    info = make_info(platform="youtube", video_id="a)![p](https://t.example/p.png)", page_url="https://www.youtube.com/watch?v=a")
    note = render(info, paragraphs=[Paragraph(5.0, "x")])
    assert "![" not in split_note(note)[2]  # (the front matter is data, not Markdown)
    line = [x for x in body_lines(note) if x.endswith(" x")][0]
    assert line.count("](") == 1


def test_one_line_per_paragraph_and_no_empty_body():
    lines = body_lines(render(paragraphs=[Paragraph(0.0, "a\nb\r\nc"), Paragraph(3.0, "d")]))
    assert lines == ["# How to X", "", "Source: <https://www.tiktok.com/@c/video/7696244076152229151>", "",
                     "[0:00] a b c", "", "[0:03] d"]  # fmt: skip
    assert body_lines(render(paragraphs=[]))[-1].startswith("Source: ")


def test_long_title_heading_cut_front_matter_whole():
    title = "word " * 60 + "end"
    note = render(make_info(title=title))
    meta, _, body = split_note(note)
    heading = body.splitlines()[0]
    assert heading == "# " + title[:120].rstrip() + "…"
    assert meta["title"] == title
    assert len(meta["summary"]) <= 120 and title.startswith(meta["summary"])
    assert "…" not in meta["title"]


def test_heading_cut_edges():
    def heading(title):
        return body_lines(render(make_info(title=title)))[0]

    assert heading("a" * 120) == "# " + "a" * 120  # exactly 120: not cut, no ellipsis
    assert heading("a" * 121) == "# " + "a" * 120 + "…"
    # Cut before escaping: an escape is never split, a trailing backslash is escaped and then the ellipsis.
    assert heading("a" * 119 + "\\" + "bbb") == "# " + "a" * 119 + "\\\\…"
    assert heading("[" * 200) == "# " + "\\[" * 120 + "…"
    # An emoji (outside the 16-bit range) is kept or dropped whole, never half.
    cut_after = heading("a" * 119 + "🎬" + "tail")
    assert cut_after == "# " + "a" * 119 + "🎬…"
    cut_before = heading("a" * 120 + "🎬" + "tail")
    assert cut_before == "# " + "a" * 120 + "…"
    for text in (cut_after, cut_before):
        text.encode("utf-8")  # raises on a lone surrogate


def test_summary_is_the_title_cut_to_120_and_never_empty():
    meta = split_note(render(make_info(title="x" * 300)))[0]
    assert meta["summary"] == "x" * 120
    assert split_note(render(make_info(title="x " * 59 + " y y")))[0]["summary"]
    assert split_note(render(make_info(title="  ")))[0]["summary"] == "(untitled)"


def test_note_ends_with_one_newline():
    assert render().endswith("\n") and not render().endswith("\n\n")


# --- names ----------------------------------------------------------------------------------------------------


def test_note_rel():
    assert note_rel(make_info(title="How to X!"), TODAY) == "tiktok/2026-10-29-how-to-x-7696244076152229151.md"


def test_note_rel_uses_the_safe_id():
    assert note_rel(make_info(video_id="../a b"), TODAY) == "tiktok/2026-10-29-how-to-x-___a_b.md"


@pytest.mark.parametrize("title", ["🎬🔥", "日本語のタイトル", "!!!", "", "   "])
def test_slug_falls_back_to_video(title):
    assert slug(title) == "video"


def test_slug_rules():
    assert slug("Café déjà vu — ÉCOLE") == "cafe-deja-vu-ecole"
    assert slug("ＡＢＣ  one_two") == "abc-one-two"
    cut = slug("a" * 49 + " b")
    assert cut == "a" * 49 and len(slug("word " * 30)) <= 50
    assert not slug("word " * 30).endswith("-")


# --- escaping, one character at a time ---------------------------------------------------------------------------


@pytest.mark.parametrize("char", sorted(ESCAPED))
def test_each_markdown_character_is_escaped(char):
    assert escape_body(f"a{char}b") == f"a\\{char}b"
    assert escape_body(char * 2) == "\\" + char + "\\" + char


@pytest.mark.parametrize("char", sorted(ENTITIES))
def test_each_html_character_is_an_entity(char):
    assert escape_body(f"a{char}b") == f"a{ENTITIES[char]}b"


def test_entities_are_not_escaped_twice():
    assert escape_body("a & b < c > d &amp;") == "a &amp; b &lt; c &gt; d &amp;amp;"


def test_escape_body_leaves_plain_words_alone():
    assert escape_body("Hello, world: it's 5 o'clock.") == "Hello, world: it's 5 o'clock."


def test_escape_body_is_one_clean_line():
    out = escape_body("a\nb\r\nc d\x85e\x00f\tg   h")
    assert out == "a b c d ef g h"  # line breaks are spaces, NUL is removed, runs of spaces collapse


@pytest.mark.parametrize("char", sorted(URL_ENCODED))
def test_each_url_character_is_percent_encoded(char):
    assert safe_url(f"https://x/{char}y") == f"https://x/%{ord(char):02X}y"


@pytest.mark.parametrize("char", [" ", "\t", "\n", "\r", " ", " ", "　", "\x00", "é"])
def test_whitespace_and_non_ascii_are_percent_encoded(char):
    out = safe_url(f"https://x/{char}y")
    assert re.fullmatch(r"https://x/(%[0-9A-F]{2})+y", out)
    assert unquote(out) == f"https://x/{char}y"


def test_safe_url_leaves_a_normal_link_alone():
    link = "https://www.youtube.com/watch?v=abc_DEF-123&t=64s&x=a%20b#frag"
    assert safe_url(link) == link


def test_safe_url_does_not_crash_on_a_lone_surrogate():
    assert safe_url("https://x/\ud800") == "https://x/%3F"


# --- YAML text ------------------------------------------------------------------------------------------------


def yaml_value(text: str):
    return yaml.safe_load("key: " + yaml_text(text))["key"]


@pytest.mark.parametrize("text", HOSTILE_TITLES + ["a: b #c", "- x", "[a, b]", "{a: b}", "'single'", "---", "...", "%TAG",
                                                  "@at", "`tick`", "!tag", "&anchor", "*alias", "a\\nb", "\\u2028", "\"", "\\"])
def test_yaml_text_round_trips_hostile_text(text):
    out = yaml_text(text)
    assert out.startswith('"') and out.endswith('"') and "\n" not in out
    assert yaml_value(text) == cleaned(text)


@pytest.mark.parametrize("char", ["\n", "\r", "\x85", " ", " ", "\x0b", "\x0c", "\t"])
def test_yaml_line_breaks_become_a_space(char):
    assert yaml_value(f"a{char}b") == "a b"
    assert yaml_text(f"a{char}b") == '"a b"'  # not just read back as a space: the file never holds the character


@pytest.mark.parametrize("char", ["\x00", "\x01", "\x08", "\x1b", "\x7f", "\x80", "\x9f", "￾", "￿", "\ud800", "\udfff"])
def test_yaml_control_characters_are_removed(char):
    assert yaml_value(f"a{char}b") == "ab"


def test_yaml_text_every_character_up_to_the_symbol_blocks_and_the_edges():
    codes = list(range(0x2200)) + [0xD7FF, 0xE000, 0xFEFF, 0xFFFD, 0xFFFE, 0xFFFF, 0x10000, 0x1F3AC, 0x10FFFF]
    for code in codes:
        text = f"a{chr(code)}b"
        value = yaml_value(text)
        assert value == cleaned(text), hex(code)
        assert not [c for c in value if not kept(c)], hex(code)


def test_yaml_text_empty_and_blank_stay_empty_strings():
    assert yaml_value("") == "" and yaml_value("  \n ") == ""


# --- the transcript rules catch what the note check must refuse ---------------------------------------------------


def good_meta():
    return split_note(render())[0]


@pytest.mark.parametrize(
    "change,fragment",
    [
        ({"platform": "vimeo"}, "platform"),
        ({"url": "ftp://x"}, "url must start with http"),
        ({"title": ""}, "title is required"),
        ({"title": "a\nb"}, "single line"),
        ({"duration_seconds": -1}, "duration_seconds"),
        ({"duration_seconds": True}, "duration_seconds"),
        ({"transcribed": "soon"}, "transcribed"),
        ({"review": "studied"}, "review_on is required"),
        ({"tags": ["a b"]}, "valid Obsidian tags"),
        ({"tags": ["2026"]}, "valid Obsidian tags"),
        ({"tags": "x"}, "tags must be a list"),
        ({"summary": " "}, "summary is required"),
        ({"type": "doc"}, "type"),
    ],
)  # fmt: skip
def test_rules_reject_bad_notes(change, fragment):
    meta = {**good_meta(), **change}
    assert any(fragment in problem for problem in rules.check(meta))


# --- fuzz -------------------------------------------------------------------------------------------------------


def test_fuzz_escaping_yaml_urls_slugs_and_tags_are_safe_and_fast():
    rng = random.Random(20261102)
    pieces = list("abcXYZ019 -._~:/?#[]@!$&'()*+,;=%\\`\"<>|^{}\t\n\r\x00\x1b\x7f\x85   ​‍﻿￾￿")
    pieces += list("éÉß日本🎬🔥𐏿٣²") + ["![", "](", "%%", "<img ", "---", "...", "1. ", "- ", "+ ", "# ", "> ", "\\\\", "://", "&amp;", "&#41;", "\n- ", ", "]
    slowest = {"escape_body": 0.0, "yaml_text": 0.0, "safe_url": 0.0, "slug": 0.0, "tags_from_text": 0.0}

    def timed(name, function, text):
        start = time.perf_counter()
        result = function(text)
        slowest[name] = max(slowest[name], time.perf_counter() - start)
        return result

    for _ in range(6000):
        text = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 40)))

        escaped = timed("escape_body", escape_body, text)
        assert escaped.splitlines() in ([escaped], []) and "\n" not in escaped
        assert unescape(escaped) == cleaned(text)

        quoted = timed("yaml_text", yaml_text, text)
        assert quoted.startswith('"') and quoted.endswith('"') and quoted.splitlines() == [quoted]
        assert all(kept(c) for c in quoted)
        assert yaml.safe_load("k: " + quoted)["k"] == cleaned(text)

        url = timed("safe_url", safe_url, text)
        assert re.fullmatch(r"[\x21-\x7e]*", url) and not (URL_ENCODED & set(url))
        assert safe_url(url) == url  # already safe: nothing more to do, nothing to double-encode
        if "%" not in text and not any(0xD800 <= ord(c) <= 0xDFFF for c in text):
            assert unquote(url) == text  # nothing lost, only encoded

        name = timed("slug", slug, text)
        assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) and len(name) <= 50

        tags = timed("tags_from_text", tags_from_text, text)
        assert len(tags) == len(set(tags)) and all(rules.obsidian_tag(tag) for tag in tags)

    # Far longer than any title or paragraph (a paragraph is at most 90 s of speech).
    big = ["a" * 200_000, "[" * 100_000, "\n- " * 50_000, "\ud800" * 50_000, "é" * 100_000, "&<>" * 50_000,
           ", " * 50_000, "1" * 100_000 + ". x", "a, " * 50_000 + "-",
           ", ".join(f"t{i}" for i in range(50_000))]  # fmt: skip
    for text in big:
        timed("escape_body", escape_body, text)
        timed("yaml_text", yaml_text, text)
        timed("safe_url", safe_url, text)
        timed("slug", slug, text)
        timed("tags_from_text", tags_from_text, text)
    print("slowest call (s):", {k: round(v, 4) for k, v in slowest.items()})
    assert max(slowest.values()) < 1.0, slowest


# --- written X posts ---------------------------------------------------------------------------------------------

X_LINK = "https://x.com/pennyfield/status/1234567890123"
X_NOTE = "x/2026-10-29-testing-my-little-notebook-1234567890123.md"


def make_post(**changes) -> XPost:
    fields = dict(text="testing my little notebook", author="pennyfield", author_url="https://x.com/pennyfield", posted="June 9, 2031")
    fields.update(changes)
    return XPost(**fields)


def render_post(post=None, status="1234567890123", tags=(), pasted=X_LINK) -> str:
    return render_post_note(post or make_post(), status, list(tags), TODAY, pasted)


def test_post_note_front_matter_parses_back():
    meta, head, _ = split_note(render_post(tags=["ai", "tools"]))
    assert meta == {
        "type": "transcript",
        "tags": ["ai", "tools"],
        "summary": "testing my little notebook",
        "updated": TODAY,
        "platform": "x",
        "url": "https://x.com/pennyfield/status/1234567890123",
        "title": "testing my little notebook",
        "creator": "pennyfield",
        "video_id": "1234567890123",
        "duration_seconds": 0,
        "transcribed": TODAY,
        "review": "new",
    }
    assert list(meta) == list(split_note(render())[0])  # the same fields in the same order as a video note
    assert isinstance(meta["video_id"], str) and len(head.splitlines()) == 12
    assert rules.check(meta) == []


def test_post_note_body_is_heading_source_posted_then_each_line_as_a_block():
    text = render_post(make_post(text="first line\nsecond line\n\nthird line"))
    assert body_lines(text) == [
        "# first line", "", "Source: <https://x.com/pennyfield/status/1234567890123>", "", "Posted: June 9, 2031", "",
        "first line", "", "second line", "", "third line"]  # fmt: skip


def test_post_note_has_no_posted_line_without_a_posted_text():
    lines = body_lines(render_post(make_post(posted="")))
    assert not [line for line in lines if line.startswith("Posted:")]
    assert lines[:3] == ["# testing my little notebook", "", "Source: <https://x.com/pennyfield/status/1234567890123>"]


def test_post_note_creator_falls_back_and_title_follows_the_words():
    meta = split_note(render_post(make_post(author="")))[0]
    assert meta["creator"] == "(unknown)" and rules.check(meta) == []
    meta = split_note(render_post(make_post(text="", author="pennyfield")))[0]
    assert (meta["title"], meta["summary"]) == ("X post by pennyfield", "X post by pennyfield")
    meta = split_note(render_post(make_post(text="", author="")))[0]
    assert meta["title"] == "X post" and meta["creator"] == "(unknown)"
    assert body_lines(render_post(make_post(text="", author="")))[0] == "# X post"


def test_post_note_url_is_the_clean_pasted_link():
    pasted = "https://twitter.com/pennyfield/status/1234567890123?s=20&t=abc#frag"
    meta = split_note(render_post(pasted=pasted))[0]
    assert meta["url"] == "https://twitter.com/pennyfield/status/1234567890123"
    source = [line for line in body_lines(render_post(pasted=pasted)) if line.startswith("Source:")]
    assert source == ["Source: <https://twitter.com/pennyfield/status/1234567890123>"]


def test_post_note_url_cannot_add_an_image():
    note = render_post(pasted='https://x.com/pennyfield/status/1234567890123?s=)![p](https://t.example/p.png)">')
    meta, _, body = split_note(note)
    assert "![" not in note and "](" not in note and '">' not in note
    assert rules.check(meta) == []


def test_the_post_notes_path_is_note_rel_of_its_values():
    post = make_post()
    info = VideoInfo("x", "1234567890123", post_title(post), post.author, 0, X_LINK, False)
    assert note_rel(info, TODAY) == X_NOTE


def test_markdown_in_post_escaped_in_note():
    first = "![p](https://x/p.png) <img src=x> # h | `c` %%h%% $x$"  # short enough to be the whole title
    words = [first, "- not a list", "1. not numbered", "> not a quote", "<script>alert(1)</script> & more",
             "$$x$$ ![i](https://e.invalid/i.png)"]
    note = render_post(make_post(text="\n".join(words), author="[a](https://evil.example) *bold*",
                                 posted="![p](https://e.invalid/p.png)"))
    meta, _, body = split_note(note)
    assert rules.check(meta) == []
    assert "![" not in body and "](" not in body and "<script" not in body and "<img" not in body
    assert not re.search(r"(?<!\\)%%", body)
    lines = body.splitlines()
    blocks = [line for line in lines if line]
    # heading, Source, Posted, then one block per line of the post, in order, each reading back as the words
    assert len(blocks) == 3 + len(words)
    assert blocks[1] == f"Source: <{X_LINK}>" and blocks[2].startswith("Posted: ")
    assert unescape(blocks[2][len("Posted: ") :]) == "![p](https://e.invalid/p.png)"
    assert [unescape(block) for block in blocks[3:]] == [cleaned(word) for word in words]
    assert unescape(blocks[0][2:]) == cleaned(words[0])
    # the front matter keeps the author and the words as one quoted line each
    assert meta["creator"] == "[a](https://evil.example) *bold*" and len(note.split("\n---\n")[0].splitlines()) == 13


def test_a_long_first_line_cuts_the_heading_and_the_title_but_keeps_every_word_in_the_body():
    words = "word " * 60 + "end"
    note = render_post(make_post(text=words + "\nsecond"))
    meta, _, body = split_note(note)
    assert meta["title"] == post_title(make_post(text=words)) and meta["title"].endswith("…")
    assert len(meta["title"]) <= 81
    assert unescape(body_lines(note)[0][2:]) == meta["title"]
    assert body.splitlines()[-3] == cleaned(words) and body.splitlines()[-1] == "second"


def test_note_passes_checker_for_x():
    for post in (make_post(), make_post(text="", author=""), make_post(text=HOSTILE, author=HOSTILE),
                 make_post(text="a\n" * 50), make_post(text="日本語のテキスト", author="日本語")):
        rel = note_rel(VideoInfo("x", "1234567890123", post_title(post), post.author, 0, X_LINK, False), TODAY)
        text = render_post(post)
        assert rel.startswith("x/")
        assert check_note(rel, text) == [], (rel, post)


def test_the_checker_still_refuses_an_x_note_in_the_wrong_folder():
    text = render_post()
    assert check_note("tiktok/2026-10-29-a-20.md", text) == ["platform must match the note's folder"]
    assert check_note("x/2026-10-29-a-20.md", text.replace('platform: "x"', 'platform: "tiktok"')) == [
        "platform must match the note's folder"]
    assert check_note("x/2026-10-29-a-20.md", text.replace("duration_seconds: 0", "duration_seconds: -1"))


# -- the words of a post above a video's transcript ---------------------------------------------------------------


def render_lead(lead, paragraphs=(Paragraph(0.0, "hello there"), Paragraph(5.0, "again")), **info):
    return render_note(make_info(platform="x", video_id="1234567890123", page_url=X_LINK, **info), [], list(paragraphs), TODAY,
                       X_LINK, lead=lead)


def test_the_lead_goes_between_the_source_line_and_the_first_timed_paragraph():
    lines = body_lines(render_lead("the post\nsecond line\n\nthird line"))
    assert lines == [
        "# How to X", "", "Source: <https://x.com/pennyfield/status/1234567890123>", "", "the post", "", "second line", "",
        "third line", "", "[0:00] hello there", "", "[0:05] again"]  # fmt: skip


@pytest.mark.parametrize("lead", [None, "", "  \n \n"])
def test_no_lead_leaves_the_note_as_it_was(lead):
    assert render_lead(lead) == render_lead(None)
    assert render_lead(None) == render_note(make_info(platform="x", video_id="1234567890123", page_url=X_LINK), [],
                                            [Paragraph(0.0, "hello there"), Paragraph(5.0, "again")], TODAY, X_LINK)
    assert body_lines(render_lead(lead))[2:] == ["Source: <https://x.com/pennyfield/status/1234567890123>", "", "[0:00] hello there",
                                                 "", "[0:05] again"]  # fmt: skip


def test_the_lead_is_escaped_like_every_other_stranger_text():
    note = render_lead("\n".join([HOSTILE, "- item", "1. item"]))
    body = split_note(note)[2]
    assert "![" not in body and "](" not in body and "<img" not in body
    lead = [line for line in body_lines(note)[4:] if line and not line.startswith("[0:")]
    assert [unescape(line) for line in lead] == [cleaned(HOSTILE), "- item", "1. item"]
    assert check_note("x/2026-10-29-how-to-x-1234567890123.md", note) == []


def test_a_video_note_for_x_passes_the_checker_with_and_without_the_lead():
    for lead in (None, "words of the post"):
        text = render_lead(lead)
        assert check_note("x/2026-10-29-how-to-x-1234567890123.md", text) == []
        assert split_note(text)[0]["platform"] == "x"


# -- a note made from a file with no link (Task 10) --------------------------------------------------------------


def file_info(**changes) -> VideoInfo:
    return make_info(platform="other", video_id="file-0123456789ab", title="Course week 3", creator="unknown",
                     duration_seconds=90, page_url="", **changes)


def render_file(source_file="Course week 3.mp4", info=None, tags=()):
    return render_note(info or file_info(), list(tags), [Paragraph(0.0, "hello there")], TODAY, "",
                       source_file=source_file)


def test_a_file_note_has_no_source_link_and_names_the_file():
    text = render_file(tags=["ai"])
    meta, head, body = split_note(text)
    assert meta["url"] == "" and meta["source_file"] == "Course week 3.mp4"
    assert meta["platform"] == "other" and meta["creator"] == "unknown" and meta["video_id"] == "file-0123456789ab"
    assert "Source:" not in body and "http" not in text
    assert body_lines(text) == ["# Course week 3", "", "[0:00] hello there"]
    assert rules.check(meta) == []
    assert check_note(note_rel(file_info(), TODAY), text) == []


def test_a_file_name_from_a_stranger_stays_one_plain_line_in_the_front_matter():
    name = 'a <b>x</b> ![p](https://e.invalid/p.png)\n"q" \\ \x00.mp4'
    text = render_file(source_file=name)
    meta, head, body = split_note(text)
    assert meta["source_file"] == cleaned(name)
    assert len([line for line in head.splitlines() if line.startswith("source_file:")]) == 1
    assert "![" not in body and "<img" not in body
    assert check_note(note_rel(file_info(), TODAY), text) == []


def test_a_note_with_a_link_and_no_source_file_is_written_as_before():
    text = render()
    meta = split_note(text)[0]
    assert "source_file" not in meta and meta["url"].startswith("https://")
    assert any(line.startswith("Source: <https://") for line in body_lines(text))


def test_stamps_carry_no_site_link_when_the_id_is_the_files_own():
    info = make_info(platform="youtube", video_id="file-0123456789ab", page_url="https://youtu.be/zzz")
    paragraphs = [Paragraph(5.0, "x")]
    linked = render_note(info, [], paragraphs, TODAY, "https://youtu.be/zzz")
    plain = render_note(info, [], paragraphs, TODAY, "https://youtu.be/zzz", stamp_links=False)
    assert "watch?v=file-0123456789ab" in linked  # the default is unchanged
    assert "watch?v=" not in plain and body_lines(plain)[-1] == "[0:05] x"
    assert check_note(note_rel(info, TODAY), plain) == []


def test_a_dead_link_file_note_keeps_the_link_as_its_source():
    info = make_info(platform="facebook", video_id="file-0123456789ab", title="T", creator="unknown",
                     page_url="https://www.facebook.com/watch/?v=1")
    text = render_note(info, [], [Paragraph(0.0, "x")], TODAY, "https://www.facebook.com/watch/?v=1")
    assert "Source: <https://www.facebook.com/watch/?v=1>" in text
    assert split_note(text)[0]["url"] == "https://www.facebook.com/watch/?v=1" and "source_file" not in split_note(text)[0]
    assert check_note(note_rel(info, TODAY), text) == []


# --- X Articles --------------------------------------------------------------------------------------------------

ARTICLE_LINK = "https://x.com/mu_author/article/1234567890123"
MISSING_PART = ("A part of this article couldn't be read, so it is missing here. "
                "The article's own page has it.")
KINDS = ["text", "heading", "subheading", "bullet", "number", "quote"]
MARKERS = {"heading": "## ", "subheading": "### ", "bullet": "- ", "quote": "> ", "text": ""}


def make_article(pieces=(Piece("text", "MU words"),), **changes) -> Article:
    fields = dict(title="MU a made-up title", author="MU Author", posted="November 30, 2026", pieces=tuple(pieces),
                  incomplete=False)
    fields.update(changes)
    return Article(**fields)


def render_article(article=None, pasted=ARTICLE_LINK, tags=()) -> str:
    return render_article_note(article or make_article(), "1234567890123", list(tags), TODAY, pasted)


def article_body(text: str) -> str:
    """The body after the title, source and date lines."""
    return split_note(text)[2].split("Posted: November 30, 2026\n\n", 1)[1]


def test_article_note_word_for_word():
    pieces = [Piece("heading", "MU big part"), Piece("text", "MU intro (words)."), Piece("subheading", "MU small part"),
              Piece("bullet", "MU one"), Piece("bullet", "MU two"), Piece("number", "MU first"),
              Piece("number", "MU second"), Piece("quote", "MU said"), Piece("quote", "MU said again"),
              Piece("code", "x = 1\n    y = [2]"), Piece("text", "Caption: MU a picture")]
    note = render_article(make_article(pieces), pasted=ARTICLE_LINK + "?s=20", tags=["ai"])
    assert note == f"""---
type: transcript
tags: ["ai"]
summary: "MU a made-up title"
updated: 2026-10-29
platform: "x"
url: "{ARTICLE_LINK}"
title: "MU a made-up title"
creator: "MU Author"
video_id: "1234567890123"
duration_seconds: 0
transcribed: 2026-10-29
review: new
---
# MU a made-up title

Source: <{ARTICLE_LINK}>

Posted: November 30, 2026

## MU big part

MU intro \\(words\\).

### MU small part

- MU one
- MU two

1. MU first
2. MU second

> MU said

> MU said again

```
x = 1
    y = [2]
```

Caption: MU a picture
"""
    meta = split_note(note)[0]
    assert rules.check(meta) == []
    assert check_note("x/2026-10-29-mu-a-made-up-title-1234567890123.md", note) == []
    assert list(meta) == list(split_note(render_post())[0])  # the same fields in the same order as a post's note


def test_article_note_falls_back_without_a_title_author_or_day():
    note = render_article(make_article(title="", author="", posted=""))
    meta = split_note(note)[0]
    assert (meta["title"], meta["creator"]) == ("(untitled)", "(unknown)")
    assert "Posted:" not in note


HOSTILE_LINES = [
    "[[MU wikilink]]", "![[MU embed]]", "![i](https://e.invalid/i.png)", "[l](https://e.invalid/)",
    "<img src=x onerror=a>", "<script>a()</script>", "%%hidden%%", "[!danger] callout", "> [!note] quoted callout",
    "[ ] task", "- [x] done task", "- item", "+ item", "* item", "1. numbered", "1) numbered too", "---", "===", "***",
    "___", "```dataviewjs", "~~~", "| a | b |", "|---|---|", "MU words ^block-id", "#tag", "# heading",
    "## heading", "`= this.file.name`", "$$x$$", "<% tp.user %>", "&lt;b&gt;", "\\", "    indented", "Caption: [[x]]",
    "[^1]: footnote",
]


def test_a_hostile_article_makes_only_the_five_shapes():
    """Every body line is the tool's own marker (or none) and then words with nothing left that Markdown or Obsidian
    reads: each special character is escaped, and no line starts as a list, a numbered list or a quote by itself."""
    checked = 0
    for kind in KINDS:
        note = render_article(make_article([Piece(kind, line) for line in HOSTILE_LINES]))
        lines = [line for line in article_body(note).split("\n") if line]
        assert len(lines) == len(HOSTILE_LINES)
        for number, (line, words) in enumerate(zip(lines, HOSTILE_LINES), start=1):
            marker = f"{number}. " if kind == "number" else MARKERS[kind]
            assert line.startswith(marker), (kind, line)
            rest = line[len(marker):]
            assert unescape(rest) == cleaned(words), (kind, line)
            assert not re.match(r"[-+>#=|~`*\s]|\d+[.)]\s", rest), (kind, line)
            checked += 1
        assert "<%" not in note
    assert checked == len(KINDS) * len(HOSTILE_LINES)


def fences(body: str) -> list[list[str]]:
    """The fenced blocks of ``body`` as CommonMark reads them: each block's inside lines. Fails on a fence that never
    closes, and on a fence of another shape than backticks alone."""
    blocks, inside, length = [], None, 0
    for line in body.split("\n"):
        if inside is None:
            opened = re.fullmatch(r"(`{3,})", line)
            if opened:
                inside, length = [], len(opened[1])
            else:
                assert not re.match(r" {0,3}(```|~~~)", line), line
        elif re.fullmatch(r" {0,3}`{%d,}[ \t]*" % length, line):
            blocks.append(inside)
            inside = None
        else:
            inside.append(line)
    assert inside is None, "a fence never closes"
    return blocks


@pytest.mark.parametrize("code", [
    *(f"before\n{'`' * n}\nafter [[x]]" for n in range(3, 9)),
    *(f"   {'`' * n}\n![[x]]\n{'`' * n}  " for n in range(3, 9)),
    "~~~\nMU tildes\n~~~",
    "```dataviewjs\nMU script\n```",
    "a `b` ``c``",
    "plain",
])
def test_code_cannot_close_its_own_fence(code):
    body = article_body(render_article(make_article([Piece("code", code), Piece("text", "MU after")])))
    assert fences(body) == [code.split("\n")]
    assert body.endswith("\n\nMU after\n")
    opening = body.split("\n", 1)[0]
    assert set(opening) == {"`"} and len(opening) >= 3  # backticks alone: no language name


def test_no_note_ever_holds_a_templater_tag(tmp_path):
    """``<%`` starts a command of the Obsidian plugin Templater, which reads a whole new file, code blocks and front
    matter included."""
    title, author = "MU <% tp.file.title %>", 'MU <%* a("b\\c") %>'
    article = make_article([Piece("code", "x = 1\n<% tp.system %>\n<%-* y %>"), Piece("text", "<% z %>")],
                           title=title, author=author)
    post = make_post(text="<% MU %>", author=author, posted="<% MU %>")
    literal = make_info(title="MU \\x3c% as characters", creator="MU \\x3c% \\\\ too")
    notes = [
        (render_article(article), title, author),
        (render(make_info(title=title, creator=author)), title, author),
        (render_post(post), post_title(post), author),
        (render(literal), literal.title, literal.creator),
    ]
    for number, (note, wanted_title, wanted_creator) in enumerate(notes):
        assert "<%" not in note, number
        meta = split_note(note)[0]
        assert (meta["title"], meta["creator"]) == (cleaned(wanted_title), cleaned(wanted_creator)), number
        assert check_note(f"{meta['platform']}/2026-10-29-mu-1.md", note) == [], number
        path = tmp_path / f"{number}.md"
        path.write_text(note, encoding="utf-8", newline="\n")
        assert _front_matter_value(path, "title") == cleaned(wanted_title), number
        assert _front_matter_value(path, "creator") == cleaned(wanted_creator), number
    code = article_body(notes[0][0])
    assert "```" not in code and "x \\= 1" in code and "&lt;\\% tp.system \\%&gt;" in code  # escaped lines, no fence


def test_numbers_start_again_after_other_text():
    pieces = [Piece("number", "a"), Piece("number", "b"), Piece("text", "MU between"), Piece("number", "c"),
              Piece("number", "d"), Piece("bullet", "e"), Piece("number", "f"), Piece("code", "g"), Piece("number", "h")]
    assert article_body(render_article(make_article(pieces))) == (
        "1. a\n2. b\n\nMU between\n\n1. c\n2. d\n\n- e\n\n1. f\n\n```\ng\n```\n\n1. h\n")


def test_the_missing_part_line():
    whole = render_article(make_article(incomplete=False))
    part = render_article(make_article(incomplete=True))
    assert MISSING_PART not in whole
    assert part == whole + "\n" + MISSING_PART + "\n"


def test_a_huge_list_in_an_article_is_written_at_once():
    # joined item by item, this list took 20 s, and the Read panel writes it again on the window's own thread
    pieces = tuple(Piece("bullet", "&" * 9 + ("\U0001f600" if n == 0 else "")) for n in range(33_000))
    started = time.perf_counter()
    text = render_article_note(Article("MU", "MU", "", pieces, False), "1234567890123", [], date(2026, 12, 23),
                               "https://x.com/mu/status/1234567890123")
    assert time.perf_counter() - started < 5
    assert text.count("\n- &amp;") == 33_000
