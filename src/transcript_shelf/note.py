"""The transcript note: front matter, body, file name.

Titles, creators, caption text and articles come from strangers. Three rules keep them harmless:

* Front matter text is one quoted YAML line (``yaml_text``) made only of characters YAML accepts; line
  breaks become spaces and control characters are removed, so a value can never spill onto another line.
* Body text is escaped for literal display (``escape_body``): every character Markdown or Obsidian gives a
  meaning is backslash-escaped, ``& < >`` become entities, and the text is one line, so a pasted caption
  cannot become an image, link, HTML, wikilink, heading, list, table, callout, embed, math or hidden comment.
  The one exception is an article's code, written as it is inside a fence (``_code_blocks``): the fence alone keeps it
  harmless, so it has no language name, is longer than any run of backticks in the code, and never holds ``<%``.
* The only live links are the tool's own: the source link and the YouTube times. Their addresses go through
  ``safe_url`` (or are built from the video id by ``youtube_time_link``).
"""

import re
import unicodedata
from datetime import date
from typing import TYPE_CHECKING

from transcript_shelf.download import VideoInfo
from transcript_shelf.links import clean_page_url
from transcript_shelf.names import safe_id
from transcript_shelf.paragraphs import Paragraph, format_time, youtube_time_link

if TYPE_CHECKING:
    from transcript_shelf.xarticle import Article, Piece
    from transcript_shelf.xpost import XPost

_HEADING_MAX = 120
_SUMMARY_MAX = 120
_SLUG_MAX = 50

# What is kept in a text value is what YAML (PyYAML, Obsidian) accepts in a file: printable ASCII, then
# U+00A0 and up, without the surrogates and the two non-characters at the end of the 16-bit range.
_LINE_BREAKS = re.compile("[\t\n\x0b\x0c\r\x85  ]")
_UNWANTED = re.compile("[^\x20-\x7e\xa0-퟿-�\U00010000-\U0010ffff]")

# ``^`` is escaped too: a line ending in ``^name`` is an Obsidian block id, which is hidden from the rendered text.
_BODY_ESCAPES = {ord(char): "\\" + char for char in "\\`*_[]()#!|~=$%^"}
_BODY_ESCAPES.update({ord("&"): "&amp;", ord("<"): "&lt;", ord(">"): "&gt;"})
_LEADING_NUMBER = re.compile(r"\d+(?=\.)")
# Every character some program takes for the end of a line (tabs are not one).
_LINE_ENDS = re.compile("\r\n|[\n\x0b\x0c\r\x85\u2028\u2029]")
_MARKS = {"heading": "## ", "subheading": "### ", "bullet": "- ", "quote": "> "}
MISSING_PART = ("A part of this article couldn't be read, so it is missing here. "
                "The article's own page has it.")

# Percent-encoded: the characters that can close or open a Markdown link, plus everything that is not printable
# ASCII (whitespace, control characters, non-ASCII). A "%" is left alone so an encoded address is not changed.
_URL_UNSAFE = re.compile("[^\x21-\x7e]|[()<>\\[\\]!\"'\\\\`]")


def clean_line(text: str) -> str:
    """One line of text: line breaks and tabs become spaces, characters YAML would refuse (controls, NUL,
    surrogates) are removed, runs of whitespace become one space, the ends are trimmed."""
    text = _UNWANTED.sub("", _LINE_BREAKS.sub(" ", text))
    return " ".join(text.split())


def clean_code(text: str) -> str:
    """Code as it is typed: uniform line ends, a tab as four spaces, the characters ``clean_line`` removes gone, and no
    blank line at either end."""
    lines = [_UNWANTED.sub("", line.replace("\t", "    ")) for line in _LINE_ENDS.split(text)]
    kept = [number for number, line in enumerate(lines) if line.strip()]
    return "\n".join(lines[kept[0] : kept[-1] + 1]) if kept else ""


def yaml_text(value: str) -> str:
    """A quoted, single-line YAML string that reads back as the cleaned text. ``<%``, which starts a command of the
    Obsidian plugin Templater (it reads a new note's front matter too), is written ``\\x3c%``."""
    quoted = clean_line(value).replace("\\", "\\\\").replace('"', '\\"')
    return '"' + quoted.replace("<%", "\\x3c%") + '"'


def escape_body(text: str) -> str:
    """The text as one line that Obsidian shows literally, with all its visible words in place."""
    line = clean_line(text).translate(_BODY_ESCAPES)
    if line.startswith(("-", "+")):
        return "\\" + line
    number = _LEADING_NUMBER.match(line)
    if number:
        return line[: number.end()] + "\\" + line[number.end() :]
    return line


def safe_url(url: str) -> str:
    """The address with ``( ) < > [ ] ! " ' \\ ```, whitespace and everything outside printable ASCII
    percent-encoded, so it can sit in a link without closing it early or adding an image."""
    return _URL_UNSAFE.sub(lambda match: "".join(f"%{byte:02X}" for byte in match[0].encode("utf-8", "replace")), url)


def slug(title: str) -> str:
    """Lowercase ASCII letters and digits joined by single dashes, at most 50 characters, ``video`` when empty."""
    ascii_text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text)[:_SLUG_MAX].strip("-") or "video"


def note_rel(info: VideoInfo, today: date) -> str:
    """The note's path inside the transcripts repo."""
    return f"{info.platform}/{today.isoformat()}-{slug(info.title)}-{safe_id(info.video_id)}.md"


def render_note(info: VideoInfo, tags: list[str], paragraphs: list[Paragraph], today: date, pasted_url: str,
                lead: str | None = None, source_file: str | None = None, stamp_links: bool = True) -> str:
    """The note of a transcribed video. ``lead`` is the words of the post the video came from (an X post): each of
    its non-empty lines goes in as its own block between the ``Source:`` line and the first timed paragraph.
    ``source_file`` is the name of the file a recording was made from: it is written as the ``source_file`` field,
    and a note with no link then has an empty ``url`` and no ``Source:`` line. ``stamp_links=False`` writes the
    YouTube times as plain ``[m:ss]`` too: the note's ``video_id`` is then the tool's own, not the site's."""
    title = clean_line(info.title) or "(untitled)"
    creator = clean_line(info.creator) or "(unknown)"
    video_id = clean_line(info.video_id) or "(unknown)"
    # The address stored is cleaned of share tracking codes before it is made safe; the line keeps the pasted
    # link as it was, because that is what gets downloaded.
    url = safe_url(clean_page_url(info.page_url if info.page_url.startswith("http") else pasted_url, info.platform))
    duration = info.duration_seconds if info.duration_seconds is not None else 0

    front = _front_matter(info.platform, url, title, creator, video_id, duration, tags, today, source_file)
    blocks = [f"# {escape_body(_heading(title))}"]
    if url:
        blocks.append(f"Source: <{url}>")
    blocks.extend(_text_blocks(lead or ""))
    blocks.extend(_paragraph_line(info, paragraph, stamp_links) for paragraph in paragraphs)
    return _document(front, blocks)


def render_post_note(post: "XPost", status_id: str, tags: list[str], today: date, pasted_url: str) -> str:
    """The note of an X post with no video: its words are the body. The same front matter as a video note, with
    platform ``x``, the post's status id as ``video_id`` (so the duplicate check works as for videos) and no length."""
    from transcript_shelf.xpost import post_title  # xpost reads text through this module, so it is imported late

    title = clean_line(post_title(post)) or "(untitled)"
    creator = clean_line(post.author) or "(unknown)"
    video_id = clean_line(status_id) or "(unknown)"
    url = safe_url(clean_page_url(pasted_url, "x"))

    front = _front_matter("x", url, title, creator, video_id, 0, tags, today)
    blocks = [f"# {escape_body(_heading(title))}", f"Source: <{url}>"]
    posted = escape_body(post.posted)
    if posted:
        blocks.append(f"Posted: {posted}")
    blocks.extend(_text_blocks(post.text))
    return _document(front, blocks)


def render_article_note(article: "Article", post_id: str, tags: list[str], today: date, pasted_url: str) -> str:
    """The note of an X Article: the front matter, title, source and date of a post's note, then the article's pieces.
    Each marker is the tool's own and every word outside code is escaped. An article with a part that could not be read says
    so last."""
    title = clean_line(article.title) or "(untitled)"
    creator = clean_line(article.author) or "(unknown)"
    video_id = clean_line(post_id) or "(unknown)"
    url = safe_url(clean_page_url(pasted_url, "x"))

    front = _front_matter("x", url, title, creator, video_id, 0, tags, today)
    blocks = [f"# {escape_body(_heading(title))}", f"Source: <{url}>"]
    posted = escape_body(article.posted)
    if posted:
        blocks.append(f"Posted: {posted}")
    blocks.extend(_article_blocks(article.pieces))
    if article.incomplete:
        blocks.append(escape_body(MISSING_PART))
    return _document(front, blocks)


def _article_blocks(pieces: "tuple[Piece, ...]") -> list[str]:
    """The items of one list are on following lines; a numbered list starts at 1 again after anything else."""
    blocks: list[list[str]] = []  # each block's lines, joined once at the end: a list can have tens of thousands
    last, number = "", 0
    for piece in pieces:
        if piece.kind == "code":
            blocks.extend([block] for block in _code_blocks(piece.text))
        else:
            if piece.kind == "number":
                number = number + 1 if last == "number" else 1
                mark = f"{number}. "
            else:
                mark = _MARKS.get(piece.kind, "")
            line = mark + escape_body(piece.text)
            if piece.kind == last and last in ("bullet", "number"):
                blocks[-1].append(line)
            else:
                blocks.append([line])
        last = piece.kind
    return ["\n".join(lines) for lines in blocks]


def _code_blocks(code: str) -> list[str]:
    """Code in a fence of backticks with no language name (a named block can be run by an Obsidian plugin), longer than
    any run of backticks inside it. Code holding ``<%`` is written as escaped lines: Templater runs its commands in code
    blocks too."""
    if "<%" in code:
        return _text_blocks(code)
    longest = max(map(len, re.findall("`+", code)), default=0)
    fence = "`" * max(3, longest + 1)
    return [f"{fence}\n{code}\n{fence}"]


def _heading(title: str) -> str:
    """The title cut to 120 characters before escaping, so an escape is never split."""
    return title if len(title) <= _HEADING_MAX else title[:_HEADING_MAX].rstrip() + "…"


def _front_matter(platform: str, url: str, title: str, creator: str, video_id: str, duration: int,
                  tags: list[str], today: date, source_file: str | None = None) -> list[str]:
    """The front matter lines; every text value is already cleaned and one quoted line comes out of each."""
    summary = title[:_SUMMARY_MAX].rstrip()
    day = today.isoformat()
    lines = [
        "type: transcript",
        "tags: [" + ", ".join(yaml_text(tag) for tag in tags) + "]",
        f"summary: {yaml_text(summary)}",
        f"updated: {day}",
        f"platform: {yaml_text(platform)}",
        f"url: {yaml_text(url)}",
    ]
    if source_file is not None:
        lines.append(f"source_file: {yaml_text(source_file)}")
    return lines + [
        f"title: {yaml_text(title)}",
        f"creator: {yaml_text(creator)}",
        f"video_id: {yaml_text(video_id)}",
        f"duration_seconds: {duration}",
        f"transcribed: {day}",
        "review: new",
    ]


def _text_blocks(text: str) -> list[str]:
    """Each non-empty line of a stranger's text as its own escaped block."""
    return [block for block in map(escape_body, text.split("\n")) if block]


def _document(front: list[str], blocks: list[str]) -> str:
    return "---\n" + "\n".join(front) + "\n---\n" + "\n\n".join(blocks) + "\n"


def _paragraph_line(info: VideoInfo, paragraph: Paragraph, stamp_links: bool = True) -> str:
    label = format_time(paragraph.start)
    if info.platform == "youtube" and stamp_links:
        stamp = f"[\\[{label}\\]]({youtube_time_link(info.video_id, paragraph.start)})"
    else:
        stamp = f"[{label}]"
    return f"{stamp} {escape_body(paragraph.text)}".rstrip()
