"""The reader: every note the writer makes comes back as the words that were spoken or posted, and a note the checker
refuses is not shown. The notes are made by the writer itself (``render_note``, ``render_post_note``)."""

import random
from datetime import date
from pathlib import Path

import pytest

from transcript_shelf import notetext
from transcript_shelf.download import VideoInfo
from transcript_shelf.note import (
    clean_line, escape_body, note_rel, render_article_note, render_note, render_post_note,
)
from transcript_shelf.notetext import Block, NoteText, note_text, plain_text
from transcript_shelf.paragraphs import Paragraph, format_time
from transcript_shelf.xarticle import Article, Piece
from transcript_shelf.xpost import XPost

TODAY = date(2026, 10, 29)
HOSTILE_TITLE = '<b>x</b> ![p](https://e.invalid/p.png) [l](https://x) # h | `c` %%hidden%% $x$ & "q" \\\\host\\share'
SPECIAL = ("50% of *people* say a_b & c<d [x](y) #1 !!! |pipe| ~wave~ a=b $5 ^up `tick` back\\slash end\\ "
           "&amp; &lt;tag&gt; \\n \\\\ 1. thing")


def info(**changes) -> VideoInfo:
    fields = dict(platform="tiktok", video_id="7696244076152229151", title="How to X", creator="Some Creator",
                  duration_seconds=64, page_url="https://www.tiktok.com/@c/video/7696244076152229151", is_live=False)
    fields.update(changes)
    return VideoInfo(**fields)


def write(tmp_path: Path, text: str, platform: str = "tiktok", name: str = "2026-10-29-how-to-x-7696.md") -> Path:
    folder = tmp_path / platform
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text(text, encoding="utf-8", newline="")
    return path


def shown(note: NoteText) -> list[tuple[str, str]]:
    return [(block.time, block.text) for block in note.blocks]


# ---- every shape the writer makes -------------------------------------------------------------------------------------

def test_reader_round_trips_every_note_shape(tmp_path):
    paragraphs = [Paragraph(0.0, "hello there"), Paragraph(65.4, SPECIAL), Paragraph(3725.0, "- dash first")]
    expected_times = [("[0:00]", "hello there"), ("[1:05]", SPECIAL), ("[1:02:05]", "- dash first")]

    # a video (TikTok)
    video = note_text(write(tmp_path, render_note(info(), ["ai"], paragraphs, TODAY, "https://vm.tiktok.com/a/")))
    assert video == NoteText("How to X", "https://www.tiktok.com/@c/video/7696244076152229151", "tiktok",
                             tuple(Block(t, x) for t, x in expected_times), 64, TODAY)

    # a YouTube video: the linked time is shown as the plain time
    youtube = info(platform="youtube", video_id="k8tuh7lucMA", page_url="https://www.youtube.com/watch?v=k8tuh7lucMA",
                   duration_seconds=372)
    text = render_note(youtube, [], paragraphs, TODAY, "https://youtu.be/k8tuh7lucMA")
    assert "[\\[0:00\\]](https://www.youtube.com/watch?v=k8tuh7lucMA&t=0s)" in text  # the writer's exact form
    note = note_text(write(tmp_path, text, "youtube", "2026-10-29-how-to-x-k8tuh7lucMA.md"))
    assert note is not None and shown(note) == expected_times
    assert (note.title, note.platform, note.url, note.seconds) == (
        "How to X", "youtube", "https://www.youtube.com/watch?v=k8tuh7lucMA", 372)
    assert "https://www.youtube.com" not in plain_text(note).split("\n", 2)[2]  # no link target in the body

    # a written X post: the Posted line, then its words, line by line
    post = XPost(text="Hot take: *agents* are 5% of it.\n\n- start with the workflow\n1. then add judgment",
                 author="Some One", author_url="https://x.com/someone", posted="March 21, 2006")
    post_note = note_text(write(
        tmp_path, render_post_note(post, "1855000000000000000", ["ai"], TODAY, "https://x.com/someone/status/1855000000000000000"),
        "x", "2026-10-29-hot-take-1855000000000000000.md"))
    assert post_note is not None
    assert shown(post_note) == [("", "Posted: March 21, 2006"), ("", "Hot take: *agents* are 5% of it."),
                                ("", "- start with the workflow"), ("", "1. then add judgment")]
    assert (post_note.platform, post_note.seconds) == ("x", 0) and not post_note.timed

    # an X video with lead text: the lead blocks come first, then the timed paragraphs
    x_video = info(platform="x", video_id="1855", page_url="https://x.com/someone/status/1855")
    lead = render_note(x_video, [], [Paragraph(2.0, "spoken")], TODAY, "", lead="Look at *this*\n\nsecond line")
    lead_note = note_text(write(tmp_path, lead, "x", "2026-10-29-look-1855.md"))
    assert lead_note is not None
    assert shown(lead_note) == [("", "Look at *this*"), ("", "second line"), ("[0:02]", "spoken")] and lead_note.timed

    # a dropped file with no link: no Source line, no address
    dropped = info(platform="other", video_id="file-0123456789ab", title="Course week 3", creator="unknown", page_url="",
                   duration_seconds=90)
    text = render_note(dropped, [], [Paragraph(0.0, "hello there")], TODAY, "", source_file="Course week 3.mp4")
    file_note = note_text(write(tmp_path, text, "other", "2026-10-29-course-week-3-file-0123456789ab.md"))
    assert file_note == NoteText("Course week 3", "", "other", (Block("[0:00]", "hello there"),), 90, TODAY)
    assert "Source:" not in plain_text(file_note)

    # a title holding markup: shown as the exact characters, whole (the heading is cut at 120, the title is not)
    marked = info(title=HOSTILE_TITLE + " " + "long " * 30)
    note = note_text(write(tmp_path, render_note(marked, [], [Paragraph(0.0, "hi")], TODAY, ""), "tiktok",
                           "2026-10-29-markup-7696.md"))
    assert note is not None and note.title == clean_line(marked.title)
    assert shown(note) == [("[0:00]", "hi")]  # the heading is the title, not a block of its own


def test_a_hand_edited_block_is_shown_as_its_raw_line(tmp_path):
    text = render_note(info(), [], [Paragraph(0.0, "first"), Paragraph(9.0, "second")], TODAY, "")
    edited = text.replace("[0:09] second", "**bold** and <b>tag</b> [link](https://e.invalid/x)\n\n"
                                           "typed &amp; by hand: **bold** and \\\\ slash\n\n"
                                           "two lines\nin one block\n\n\n\n[0:30] after")
    note = note_text(write(tmp_path, edited))
    assert note is not None
    assert shown(note) == [
        ("[0:00]", "first"),
        ("", "**bold** and <b>tag</b> [link](https://e.invalid/x)"),  # a line the writer would escape: as written
        ("", "typed &amp; by hand: **bold** and \\\\ slash"),         # one that has escapes but is not the writer's: not undone
        ("", "two lines\nin one block"),                                # a block of several lines: as written
        ("[0:30]", "after"),
    ]


def test_an_edited_heading_or_source_line_is_not_dropped(tmp_path):
    text = render_note(info(), [], [Paragraph(0.0, "first")], TODAY, "")
    edited = text.replace("# How to X", "# A different heading").replace(
        "Source: <https://www.tiktok.com/@c/video/7696244076152229151>", "Source: <https://e.invalid/other>")
    note = note_text(write(tmp_path, edited))
    assert note is not None and note.title == "How to X"
    assert shown(note) == [("", "# A different heading"), ("", "Source: <https://e.invalid/other>"), ("[0:00]", "first")]


def test_a_time_link_that_is_not_the_writers_is_shown_as_written(tmp_path):
    youtube = info(platform="youtube", video_id="k8tuh7lucMA", page_url="https://www.youtube.com/watch?v=k8tuh7lucMA")
    text = render_note(youtube, [], [Paragraph(0.0, "first")], TODAY, "")
    edited = text.replace("https://www.youtube.com/watch?v=k8tuh7lucMA&t=0s", "https://e.invalid/steal")
    note = note_text(write(tmp_path, edited, "youtube", "2026-10-29-how-to-x-k8tuh7lucMA.md"))
    assert note is not None
    assert shown(note) == [("", "[\\[0:00\\]](https://e.invalid/steal) first")]


def test_literal_backslash_and_entity_text_kept(tmp_path):
    spoken = ["a \\n b", "\\\\server\\share", "&amp; and &lt;b&gt; and &#35;", "trailing backslash\\", "\\- not a list",
              "\\1\\. nor this", "12\\. and 12. and \\.", "<script>alert(1)</script>", "&&amp;;"]
    paragraphs = [Paragraph(float(index), text) for index, text in enumerate(spoken)]
    note = note_text(write(tmp_path, render_note(info(), [], paragraphs, TODAY, "")))
    assert note is not None
    assert [text for _time, text in shown(note)] == spoken  # each escape undone once, never twice


def test_what_the_writer_escapes_always_comes_back(tmp_path):
    rng = random.Random(24)
    alphabet = list("\\`*_[]()#!|~=$%^&<>-+.0123456789 abcXYZ:;") + ["é", "🎬", "&amp;", "\\\\", "1.", "- "]
    texts = []
    for _ in range(300):
        texts.append("".join(rng.choice(alphabet) for _ in range(rng.randint(1, 40))))
    paragraphs = [Paragraph(float(index), text) for index, text in enumerate(texts)]
    note = note_text(write(tmp_path, render_note(info(), [], paragraphs, TODAY, "")))
    assert note is not None
    wanted = [(f"[{format_time(i)}]", clean_line(t)) for i, t in enumerate(texts)]
    assert len(note.blocks) == len(wanted) == 300
    for got, (time, text) in zip(note.blocks, wanted):
        assert (got.time, got.text) == (time, text)  # a paragraph of only spaces writes just its time: empty text


def test_plain_text_is_title_source_then_each_block(tmp_path):
    text = render_note(info(), [], [Paragraph(0.0, "one"), Paragraph(21.0, "two")], TODAY, "")
    note = note_text(write(tmp_path, text))
    assert plain_text(note) == ("How to X\nSource: https://www.tiktok.com/@c/video/7696244076152229151\n\n"
                                "[0:00] one\n\n[0:21] two")
    post = note_text(write(tmp_path, render_post_note(XPost("words", "a", "", "Today"), "55", [], TODAY,
                                                      "https://x.com/a/status/55"), "x", "2026-10-29-words-55.md"))
    assert plain_text(post) == "words\nSource: https://x.com/a/status/55\n\nPosted: Today\n\nwords"


def test_one_text_for_the_screen_copy_and_save(tmp_path):
    """``body_text`` is what the panel shows, ``plain_text`` is the title and source then that, and ``export_text`` (Copy all
    and Save as text) is ``plain_text`` with Windows line ends: one text, three views of it."""
    text = render_note(info(), [], [Paragraph(0.0, "one"), Paragraph(21.0, "two é")], TODAY, "")
    note = note_text(write(tmp_path, text))
    assert note is not None
    assert notetext.body_text(note) == "[0:00] one\n\n[0:21] two é"
    assert plain_text(note) == note.title + "\nSource: " + note.url + "\n\n" + notetext.body_text(note)
    exported = notetext.export_text(note)
    assert exported == plain_text(note).replace("\n", "\r\n") and "\r\n\r\n" in exported
    assert "\n" not in exported.replace("\r\n", "")  # no bare line feed anywhere
    stray = NoteText("t", "", "other", (Block("", "a\rb\r\nc"),))  # a raw block with other line ends is made uniform
    assert notetext.export_text(stray) == "t\r\n\r\na\r\nb\r\nc"


# ---- an X Article ------------------------------------------------------------------------------------------------------

ARTICLE_LINK = "https://x.com/someone/status/1234567890123"


def article(*pieces: tuple[str, str], incomplete=False) -> str:
    return render_article_note(Article("MU title", "MU author", "November 30, 2026", tuple(Piece(*p) for p in pieces),
                                       incomplete), "1234567890123", [], TODAY, ARTICLE_LINK)


def read_article(tmp_path, text: str) -> NoteText:
    note = note_text(write(tmp_path, text, "x", "2026-10-29-mu-title-1234567890123.md"))
    assert note is not None
    return note


EVERY_KIND = [("text", "MU 1. intro *bold*"), ("heading", "MU part (one)"), ("subheading", "MU small #part"), ("bullet", "MU a_b"),
              ("bullet", "- MU dash"), ("number", "MU first"), ("number", "2. MU second"), ("quote", "> MU said"),
              ("quote", "MU again"), ("code", "x = 1\n    y = [2]"), ("number", "MU new list"), ("text", "## not a heading")]


def test_an_article_note_reads_back_as_its_words(tmp_path):
    note = read_article(tmp_path, article(*EVERY_KIND, incomplete=True))
    assert note.blocks == (
        Block("", "Posted: November 30, 2026"),
        Block("", "MU 1. intro *bold*"),
        Block("", "MU part (one)", "heading"),
        Block("", "MU small #part", "subheading"),
        Block("", "MU a_b", "item", "•"),
        Block("", "- MU dash", "item", "•"),
        Block("", "MU first", "item", "1."),
        Block("", "2. MU second", "item", "2."),
        Block("", "> MU said", "quote", ">"),
        Block("", "MU again", "quote", ">"),
        Block("", "x = 1\n    y = [2]", "code"),
        Block("", "MU new list", "item", "1."),
        Block("", "## not a heading"),
        Block("", "A part of this article couldn't be read, so it is missing here. The article's own page has it."),
    )
    assert not note.timed
    assert Block("", "words") == Block("", "words", "", "")  # a block with no kind is the one every other note gives


def test_code_with_blank_lines_is_one_block(tmp_path):
    code = "def a():\n    return 1\n\n\n# ## not a heading\n```\n- not an item\n\n1. not a number\n```\n\nend"
    note = read_article(tmp_path, article(("text", "MU before"), ("code", code), ("text", "MU after")))
    assert note.blocks[1:] == (Block("", "MU before"), Block("", code, "code"), Block("", "MU after"))
    two = read_article(tmp_path, article(("code", "a\n\nb"), ("code", "c")))
    assert two.blocks[1:] == (Block("", "a\n\nb", "code"), Block("", "c", "code"))


def test_a_fence_that_never_closes_swallows_nothing(tmp_path):
    text = article(("text", "MU before"), ("code", "a\n\nb"), ("heading", "MU part"))
    opened = text.replace("b\n```\n", "b\n")
    assert opened != text
    assert read_article(tmp_path, opened).blocks[1:] == (
        Block("", "MU before"), Block("", "```\na"), Block("", "b"), Block("", "MU part", "heading"))
    # a shorter fence does not close a longer one
    longer = text.replace("```\na", "````\na")
    assert read_article(tmp_path, longer).blocks[2:4] == (Block("", "````\na"), Block("", "b\n```"))


@pytest.mark.parametrize("line", [
    "#### MU four", "##MU no space", "##  MU two spaces", "## MU **bold**", "- MU *lean*", "-  MU two spaces", "* MU star",
    "+ MU plus", "2. MU starts at two", "01. MU zero", "1) MU bracket", "> MU [l](https://e.invalid/)", ">MU no space",
    "- MU one\n2. MU two", "1. MU one\n1. MU one again", "- MU one\nMU more", "## MU a\n## MU b", "> MU a\n> MU b",
    "```python\nMU named\n```", "~~~\nMU tildes\n~~~", "````\nMU longer than it need be\n````", "```\nMU code\n```\nMU more",
    "```\n```", "```\n<% MU %>\n```", "```\n\tMU a tab\n```", "MU words\n```\nMU code\n```", "- ", "## ", " - MU indented",
])
def test_a_marker_line_that_is_not_the_writers_stays_raw(tmp_path, line):
    text = article(("text", "MU before"), ("text", "MU here"), ("text", "MU after")).replace("MU here", line)
    assert read_article(tmp_path, text).blocks[1:] == (
        Block("", "MU before"), Block("", line), Block("", "MU after"))


def test_code_the_writer_would_have_trimmed_stays_raw(tmp_path):
    text = article(("text", "MU before"), ("text", "MU here")).replace("MU here", "```\n\nMU code\n```")
    assert read_article(tmp_path, text).blocks[1:] == (
        Block("", "MU before"), Block("", "```"), Block("", "MU code\n```"))


def test_copy_and_save_give_marks_and_no_markdown(tmp_path):
    note = read_article(tmp_path, article(*EVERY_KIND))
    body = """Posted: November 30, 2026

MU 1. intro *bold*

MU part (one)

MU small #part

• MU a_b
• - MU dash

1. MU first
2. 2. MU second

> > MU said

> MU again

x = 1
    y = [2]

1. MU new list

## not a heading"""
    assert notetext.body_text(note) == body
    assert plain_text(note) == f"MU title\nSource: {ARTICLE_LINK}\n\n{body}"
    assert notetext.export_text(note) == plain_text(note).replace("\n", "\r\n")
    empty = NoteText("MU title", "", "x", ())
    assert plain_text(empty) == "MU title"


# ---- a note that is not shown -----------------------------------------------------------------------------------------

def good_text() -> str:
    return render_note(info(), [], [Paragraph(0.0, "hello")], TODAY, "")


@pytest.mark.parametrize("make", [
    lambda text: text.replace("type: transcript", "type: note"),
    lambda text: text.replace('platform: "tiktok"', 'platform: "youtube"'),  # not the folder's platform
    lambda text: text.replace("---\n", "", 1),
    lambda text: text.replace("review: new", "review: !!python/object/apply:os.system ['x']"),
    lambda text: "---\nfoo: &a [*a]\n---\nbody",
    lambda text: text.replace('title: "How to X"', 'title: ""'),
], ids=["type", "folder", "no-front-matter", "tag", "alias", "no-title"])
def test_a_note_failing_the_checker_gives_none(tmp_path, make):
    assert note_text(write(tmp_path, make(good_text()))) is None


def test_a_note_that_cannot_be_read_gives_none(tmp_path):
    assert note_text(tmp_path / "tiktok" / "2026-10-29-missing.md") is None
    assert note_text(tmp_path) is None  # a folder
    path = write(tmp_path, "x")
    path.write_bytes(b"---\ntype: transcript\n\xff\xfe\n---\n")
    assert note_text(path) is None  # not UTF-8
    huge = write(tmp_path, good_text() + "x" * (notetext.MAX_BYTES + 1), name="2026-10-29-huge-7696.md")
    assert note_text(huge) is None  # more than a note ever is


def test_a_path_with_the_wrong_shape_gives_none(tmp_path):
    path = write(tmp_path, good_text(), "tiktok", "not-a-note-name.md")
    assert note_text(path) is None
    elsewhere = write(tmp_path, good_text(), "unknown", "2026-10-29-how-to-x-7696.md")
    assert note_text(elsewhere) is None


def test_a_byte_order_mark_and_windows_line_ends_are_read(tmp_path):
    text = render_note(info(), [], [Paragraph(0.0, "one"), Paragraph(5.0, "two")], TODAY, "")
    path = write(tmp_path, text.replace("\n", "\r\n"))
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    note = note_text(path)
    assert note is not None and shown(note) == [("[0:00]", "one"), ("[0:05]", "two")]


def test_writer_and_reader_agree_on_the_escape_table():
    assert escape_body("a*b") == "a\\*b"  # the table the reader undoes is the writer's own
    assert note_rel(info(), TODAY).startswith("tiktok/2026-10-29-")
