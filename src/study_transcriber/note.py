"""The transcript note: front matter, body, file name.

Titles, creators and caption text come from strangers. Three rules keep them harmless:

* Front matter text is one quoted YAML line (``yaml_text``) made only of characters YAML accepts; line
  breaks become spaces and control characters are removed, so a value can never spill onto another line.
* Body text is escaped for literal display (``escape_body``): every character Markdown or Obsidian gives a
  meaning is backslash-escaped, ``& < >`` become entities, and the text is one line, so a pasted caption
  cannot become an image, link, HTML, wikilink, heading, list, table, callout, embed, math or hidden comment.
* The only live links are the tool's own: the source link and the YouTube times. Their addresses go through
  ``safe_url`` (or are built from the video id by ``youtube_time_link``).
"""

import re
import unicodedata
from datetime import date

from study_transcriber.download import VideoInfo
from study_transcriber.links import clean_page_url
from study_transcriber.names import safe_id
from study_transcriber.paragraphs import Paragraph, format_time, youtube_time_link

_HEADING_MAX = 120
_SUMMARY_MAX = 120
_SLUG_MAX = 50

# What is kept in a text value is what YAML (PyYAML, Obsidian) accepts in a file: printable ASCII, then
# U+00A0 and up, without the surrogates and the two non-characters at the end of the 16-bit range.
_LINE_BREAKS = re.compile("[\t\n\x0b\x0c\r\x85  ]")
_UNWANTED = re.compile("[^\x20-\x7e\xa0-퟿-�\U00010000-\U0010ffff]")

_BODY_ESCAPES = {ord(char): "\\" + char for char in "\\`*_[]()#!|~=$%"}
_BODY_ESCAPES.update({ord("&"): "&amp;", ord("<"): "&lt;", ord(">"): "&gt;"})
_LEADING_NUMBER = re.compile(r"\d+(?=\.)")

# Percent-encoded: the characters that can close or open a Markdown link, plus everything that is not printable
# ASCII (whitespace, control characters, non-ASCII). A "%" is left alone so an encoded address is not changed.
_URL_UNSAFE = re.compile("[^\x21-\x7e]|[()<>\\[\\]!\"'\\\\`]")


def clean_line(text: str) -> str:
    """One line of text: line breaks and tabs become spaces, characters YAML would refuse (controls, NUL,
    surrogates) are removed, runs of whitespace become one space, the ends are trimmed."""
    text = _UNWANTED.sub("", _LINE_BREAKS.sub(" ", text))
    return " ".join(text.split())


def yaml_text(value: str) -> str:
    """A quoted, single-line YAML string that reads back as the cleaned text."""
    return '"' + clean_line(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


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


def render_note(info: VideoInfo, tags: list[str], paragraphs: list[Paragraph], today: date, pasted_url: str) -> str:
    title = clean_line(info.title) or "(untitled)"
    creator = clean_line(info.creator) or "(unknown)"
    video_id = clean_line(info.video_id) or "(unknown)"
    summary = title[:_SUMMARY_MAX].rstrip()
    # The heading is cut before escaping, so an escape is never split.
    heading = title if len(title) <= _HEADING_MAX else title[:_HEADING_MAX].rstrip() + "…"
    # The address stored is cleaned of share tracking codes before it is made safe; the line keeps the pasted
    # link as it was, because that is what gets downloaded.
    url = safe_url(clean_page_url(info.page_url if info.page_url.startswith("http") else pasted_url, info.platform))
    duration = info.duration_seconds if info.duration_seconds is not None else 0
    day = today.isoformat()

    front = [
        "type: transcript",
        "tags: [" + ", ".join(yaml_text(tag) for tag in tags) + "]",
        f"summary: {yaml_text(summary)}",
        f"updated: {day}",
        f"platform: {yaml_text(info.platform)}",
        f"url: {yaml_text(url)}",
        f"title: {yaml_text(title)}",
        f"creator: {yaml_text(creator)}",
        f"video_id: {yaml_text(video_id)}",
        f"duration_seconds: {duration}",
        f"transcribed: {day}",
        "review: new",
    ]
    blocks = [f"# {escape_body(heading)}", f"Source: <{url}>"]
    blocks.extend(_paragraph_line(info, paragraph) for paragraph in paragraphs)
    return "---\n" + "\n".join(front) + "\n---\n" + "\n\n".join(blocks) + "\n"


def _paragraph_line(info: VideoInfo, paragraph: Paragraph) -> str:
    label = format_time(paragraph.start)
    if info.platform == "youtube":
        stamp = f"[\\[{label}\\]]({youtube_time_link(info.video_id, paragraph.start)})"
    else:
        stamp = f"[{label}]"
    return f"{stamp} {escape_body(paragraph.text)}".rstrip()
