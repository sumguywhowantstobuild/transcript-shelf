"""Written X posts: the post's words and author, read from X's own embed service.

An X post with no video has nothing to transcribe, so its words are saved as the note's body. X answers an
``oembed`` request with JSON whose ``html`` is a ``<blockquote>`` holding the post. That html is a stranger's text,
so it is never kept or shown as html: it is read with ``html.parser`` and only the text nodes inside the post's
``<p>`` paragraphs are taken (a ``<br>`` is a line break, a link is its visible text, the contents of ``<script>``
and ``<style>`` and every comment, tag and attribute are dropped). What this module hands on is plain text; the
note writer escapes it again before it goes into a file (``note.escape_body``).

The embed cuts a long post (over 280 characters) short and ends it with an ellipsis (``looks_cut``). The whole text is in
the answer yt-dlp gets from X for the same post, which yt-dlp itself drops; ``whole_text`` reads it out of yt-dlp's page
dump, and ``previewed_link`` reads there that a post yt-dlp fails on only previews a link. The embed answers nothing for a
deleted or protected post. What went wrong is worded by the caller in plain English, never in X's own text.
"""

import base64
import json
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from html.parser import HTMLParser

from transcript_shelf import links, net
from transcript_shelf.note import clean_line

TEXT_MAX = 25_000  # characters of a post kept; an X post is far shorter even for the longest paid account
HTML_MAX = 200_000  # characters of embed html read; a real embed is under 2 000, so more is not an embed
POSTED_MAX = 100  # the date text ("March 21, 2006") is cut here
AUTHOR_MAX = 200  # X names are 50 characters; the cut is for a hostile answer
TITLE_MAX = 80  # the title is cut at the last space before this many characters
DUMP_LINE_MAX = 4_000_000  # characters of one line of yt-dlp's page dump; X's answer for one post is a few thousand
READ_MESSAGE = "This X post can't be read."
_AUTHOR_LINK_PREFIXES = ("https://x.com/", "https://twitter.com/")
_TRAILING_LINKS = ("https://t.co/", "pic.twitter.com/", "pic.x.com/")  # what the embed puts after a cut post's ellipsis

# The only shapes of an X post address: ``x.com`` or ``twitter.com`` (with ``www.`` or ``mobile.`` at most), then
# ``/<name>/status/<digits>`` or ``/i/web/status/<digits>``, then nothing, or ``/``, ``?`` or ``#`` and whatever
# follows (``/photo/1``, ``?s=20``). No port, no user name in front of the host, no other host, only ASCII digits.
# No quantifier here can overlap another, so the match is linear in the link's length.
_STATUS = re.compile(
    r"https?://(?:(?:www|mobile)\.)?(?:x|twitter)\.com/(?:[A-Za-z0-9_]+|i/web)/status/([0-9]+)(?:[/?#]\S*)?",
    re.IGNORECASE | re.ASCII,
)


@dataclass(frozen=True)
class XPost:
    text: str
    author: str
    author_url: str
    posted: str


class XPostError(Exception):
    """The post could not be read; the message is plain words and never holds X's text."""


def status_id(url: str) -> str | None:
    """The digits of an X status link, or None for any other text (a ``t.co`` link included)."""
    found = _STATUS.fullmatch(url)
    return found[1] if found else None


def oembed_url(url: str) -> str:
    clean = links.clean_page_url(url, "x")
    return "https://publish.x.com/oembed?url=" + urllib.parse.quote(clean, safe="") + "&omit_script=1&dnt=true"


def fetch_post(url: str, get: Callable[[str], object] = net.get_json) -> XPost:
    """Ask X's embed service for the post at ``url`` and read its words, author and date. Raises ``XPostError`` for
    a failed call, an answer of the wrong shape, or a post with neither words nor an author."""
    try:
        data = get(oembed_url(url))
    except net.NetError:
        raise XPostError(READ_MESSAGE) from None
    if not isinstance(data, dict) or not isinstance(data.get("html"), str) or len(data["html"]) > HTML_MAX:
        raise XPostError(READ_MESSAGE)  # too much html is refused before the parser sees any of it
    reader = _Reader()
    try:
        reader.feed(data["html"])
        reader.close()
    except Exception:  # a parser that gives up on strange html is a post that cannot be read
        raise XPostError(READ_MESSAGE) from None
    if not reader.found:  # the post is the embed's blockquote; html without one is not a post
        raise XPostError(READ_MESSAGE)
    text, posted = reader.result()
    name = data.get("author_name")
    author = clean_line(name)[:AUTHOR_MAX].rstrip() if isinstance(name, str) else ""
    if not text and not author:
        raise XPostError(READ_MESSAGE)
    author_url = data.get("author_url")
    if not (isinstance(author_url, str) and author_url.startswith(_AUTHOR_LINK_PREFIXES)):
        author_url = ""
    return XPost(text, author, author_url, posted)


def looks_cut(text: str) -> bool:
    """Whether the embed's words look cut short: they end with an ellipsis, or with one and the post's links after it.
    (An author may end a post that way too, so this is a reason to look for the whole text, never proof.)"""
    words = text.split()
    while words and words[-1].startswith(_TRAILING_LINKS):
        words.pop()
    return bool(words) and words[-1].endswith("…")


def whole_text(dump: str, sid: str) -> str | None:
    """The whole words of the long post ``sid``, from what yt-dlp prints with ``--dump-pages``: each answer it got is one
    line of base64. ``""`` when X does not mark the post as long and X's own short text ends with an ellipsis too: its author
    wrote it, and the embed's words are all of it. (X cuts a long post's short text with no ellipsis; the embed adds one.)
    None when the dump does not tell: no answer for this post, or not in the shape known. Only the answer's own post counts,
    by its id, so a quoted post is never taken for it. The text is plain text, cleaned as the embed's is."""
    for line in dump.splitlines():
        post = _dumped_post(line.strip())
        if post is None or post.get("rest_id") != sid:
            continue
        if post.get("note_tweet") is None:
            short = _at(post, "legacy", "full_text")
            return "" if isinstance(short, str) and looks_cut(short) else None
        text = _at(post, "note_tweet", "note_tweet_results", "result", "text")
        if not isinstance(text, str):
            return None
        lines = map(clean_line, text.replace("\r\n", "\n").split("\n"))
        return "\n".join(lines).strip()[:TEXT_MAX].rstrip() or None
    return None


def previewed_link(dump: str, sid: str) -> str | None:
    """The address a link preview leads to ("" when it isn't given), when X's own answer for the post ``sid``, in
    yt-dlp's page dump, shows such a preview and no video, in the post or in the one it quotes. None when there is a video or
    the dump does not tell. The address is a stranger's text: the caller checks it."""
    for line in dump.splitlines():
        post = _dumped_post(line.strip())
        if post is None or post.get("rest_id") != sid:
            continue
        card = _at(post, "card", "legacy", "name")
        if not isinstance(card, str) or card.split(":")[-1] not in ("summary", "summary_large_image"):
            return None
        quoted = _at(post, "quoted_status_result", "result")
        inner = _at(quoted, "tweet")
        if not (_has_no_video(post) and _has_no_video(inner if isinstance(inner, dict) else quoted)):
            return None
        return _expanded(post, _at(post, "card", "legacy", "url"))
    return None


def _expanded(post: dict, short: object) -> str:
    """The whole address behind the post's link ``short`` (``https://t.co/...``), or "". A long post keeps its links with
    its long text."""
    for given in (_at(post, "legacy", "entities", "urls"),
                  _at(post, "note_tweet", "note_tweet_results", "result", "entity_set", "urls")):
        for link in given if isinstance(given, list) else []:
            address = _at(link, "expanded_url")
            if isinstance(short, str) and _at(link, "url") == short and isinstance(address, str):
                return address
    return ""


def _has_no_video(post: object) -> bool:
    """Whether the post's media are pictures at most (X calls a video ``video`` or ``animated_gif``)."""
    media = _at(post, "legacy", "extended_entities", "media")
    if media is None:
        return _at(post, "legacy", "extended_entities") is None
    return isinstance(media, list) and all(_at(item, "type") == "photo" for item in media)


def _dumped_post(line: str) -> dict | None:
    """The post in one line of the page dump, or None for any other line. X puts some posts one level deeper."""
    if not line or len(line) > DUMP_LINE_MAX:
        return None
    try:
        answer = json.loads(base64.b64decode(line, validate=True))
    except (ValueError, RecursionError):  # not base64, not UTF-8 or not JSON: one of yt-dlp's own lines
        return None
    result = _at(answer, "data", "tweetResult", "result")
    inner = _at(result, "tweet")
    post = inner if isinstance(inner, dict) else result
    return post if isinstance(post, dict) else None


def _at(value: object, *keys: str) -> object:
    """The value under ``keys``, one inside the other; None as soon as one is missing or is not an object."""
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def post_title(post: XPost) -> str:
    """The note's title: the post's first line of words, cut at the last space before 80 characters (``…`` added),
    ``X post by <author>`` when there are no words, ``X post`` when there is no author either."""
    first = next((line for line in map(clean_line, post.text.split("\n")) if line), "")
    if not first:
        author = clean_line(post.author)
        return f"X post by {author}" if author else "X post"
    if len(first) <= TITLE_MAX:
        return first
    cut = first.rfind(" ", 0, TITLE_MAX + 1)
    return (first[:cut] if cut > 0 else first[:TITLE_MAX]).rstrip() + "…"


class _Reader(HTMLParser):
    """Reads the first ``<blockquote>`` only: the visible text of each ``<p>`` in it and, after the last one, the text
    of the last ``<a>`` before the blockquote closes. Whatever is outside it, and any later blockquote, is ignored."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found = False  # a blockquote has been seen
        self._depth = 0  # blockquotes open (a nested one belongs to the post); 0 outside the post
        self._done = False  # the first blockquote has closed
        self._skipping = 0  # depth inside <script> / <style>: their contents are code, not words
        self._in_p = False
        self._lines: list[str] = []  # the finished lines of the paragraph being read
        self._line: list[str] = []  # the text pieces of the line being read
        self._paragraphs: list[str] = []
        self._anchor: list[str] | None = None  # the text of an <a> outside every <p>, while one is open
        self._posted = ""

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in ("script", "style"):
            self._skipping += 1
        elif self._skipping:
            return
        elif tag == "blockquote":
            if not self._done:
                self.found = True
                self._depth += 1
        elif not self._depth:
            return
        elif tag == "p":
            self._end_paragraph()  # a <p> inside a <p> ends the first, as in a browser
            self._in_p = True
        elif tag == "br" and self._in_p:
            self._end_line()
        elif tag == "a" and not self._in_p:
            self._anchor = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self._skipping = max(0, self._skipping - 1)
        elif self._skipping:
            return
        elif tag == "blockquote":
            if self._depth:
                self._depth -= 1
                if not self._depth:  # the post ends here: an open <p> is finished, an open <a> is dropped
                    self._end_paragraph()
                    self._anchor = None
                    self._done = True
        elif not self._depth:
            return
        elif tag == "p":
            self._end_paragraph()
        elif tag == "a" and self._anchor is not None:
            self._posted = clean_line("".join(self._anchor))[:POSTED_MAX].rstrip()
            self._anchor = None

    def handle_data(self, data: str) -> None:
        if self._skipping or not self._depth:
            return
        if self._in_p:
            self._line.append(data)
        elif self._anchor is not None:
            self._anchor.append(data)

    def _end_line(self) -> None:
        self._lines.append(clean_line("".join(self._line)))
        self._line = []

    def _end_paragraph(self) -> None:
        if not self._in_p:
            return
        self._end_line()
        lines = self._lines
        self._lines, self._in_p = [], False
        with_words = [index for index, line in enumerate(lines) if line]
        if with_words:  # blank lines at either end of a paragraph are not part of the post
            self._paragraphs.append("\n".join(lines[with_words[0] : with_words[-1] + 1]))
        self._posted = ""  # only a link after the last </p> is the date

    def result(self) -> tuple[str, str]:
        """The words (at most ``TEXT_MAX`` characters) and the date text, once the html has been read."""
        self._end_paragraph()
        return "\n".join(self._paragraphs)[:TEXT_MAX].rstrip(), self._posted
