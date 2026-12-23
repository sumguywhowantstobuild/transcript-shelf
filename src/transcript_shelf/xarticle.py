"""X Articles: the title, author, day and text of the article behind a post.

X's own page reads an article by the number of the post it came with (``net.x_article``). The answer is a stranger's text
in X's shape, so every level is checked before it is used, and what comes out is plain pieces of a few kinds; the note
writer puts its own marker in front of each and escapes the words (``note.render_article_note``).

The text is built from the article's blocks and the entities they name, never from the answer's ``plain_text``: code and
tables are only in a block's ``MARKDOWN`` entity. An article comes out whole, or with ``incomplete`` set when a part of it
is of a kind that is not known, or not at all (``XArticleError``); it is never cut short.
"""

import re
from dataclasses import dataclass
from datetime import date, timedelta

from transcript_shelf.note import clean_code, clean_line
from transcript_shelf.xpost import AUTHOR_MAX, _at

TEXT_MAX = 300_000  # characters of an article's pieces; a longer one is refused
TITLE_MAX = 300
READ_MESSAGE = "This X Article can't be read."

# The hosts, schemes and endings of ``xpost._STATUS``. ``/<name>/article/<digits>`` carries the post's number;
# ``/i/article/<digits>`` carries the article's own, which X is not asked by, so ``i`` is not a name.
_HOST = r"https?://(?:(?:www|mobile)\.)?(?:x|twitter)\.com/"
_END = r"(?:[/?#]\S*)?"
_POST_LINK = re.compile(_HOST + r"(?!i/)[A-Za-z0-9_]+/article/([0-9]+)" + _END, re.IGNORECASE | re.ASCII)
_ENTITY_LINK = re.compile(_HOST + r"i/article/[0-9]+" + _END, re.IGNORECASE | re.ASCII)

_KINDS = {"unstyled": "text", "header-one": "heading", "unordered-list-item": "bullet", "ordered-list-item": "number",
          "blockquote": "quote"}
_ONE_PIECE = ("heading", "subheading", "bullet", "number")  # a line break inside one of these is a space
_LEFT_OUT = ("TWEET", "DIVIDER", "LINK", "TWEMOJI")  # a LINK's and a TWEMOJI's characters are in the block's text
_OPENING_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")
_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November",
           "December")
_LAST_SECOND = 4_102_444_800  # the start of 2100: a later publishing time is not a time


@dataclass(frozen=True)
class Piece:
    """``kind``: ``text``, ``heading``, ``subheading``, ``bullet``, ``number``, ``quote`` or ``code``. ``text`` is one
    cleaned line, except for ``code``, which may hold several."""

    kind: str
    text: str


@dataclass(frozen=True)
class Article:
    title: str
    author: str
    posted: str
    pieces: tuple[Piece, ...]
    incomplete: bool


@dataclass(frozen=True)
class _Held:
    """What an entity adds to a block that names it."""

    piece: Piece | None = None
    missing: bool = False  # it holds words that can't be read
    unknown: bool = False  # it is of a kind that is not known: something is missing when its block has no words either


class XArticleError(Exception):
    """The article could not be read; the message is plain words and never holds X's text."""


def post_id(url: str) -> str | None:
    """The post's number in ``/<name>/article/<digits>``, or None for any other text."""
    found = _POST_LINK.fullmatch(url)
    return found[1] if found else None


def is_entity_link(url: str) -> bool:
    """Whether ``url`` is ``/i/article/<digits>``, an article by its own number."""
    return _ENTITY_LINK.fullmatch(url) is not None


def read_article(answer: object, post_id: str) -> Article:
    """The article of post ``post_id`` in X's answer. Raises ``XArticleError`` for an answer about another post, one
    with no article or of another shape, an article with nothing to keep, or one over ``TEXT_MAX`` characters."""
    found = _at(answer, "data", "tweet_result_by_rest_id")
    if _at(found, "rest_id") != post_id:
        raise XArticleError(READ_MESSAGE)
    result = _at(found, "result")
    inner = _at(result, "tweet")  # X puts some posts one level deeper
    post = inner if isinstance(inner, dict) else result
    article = _at(post, "article", "article_results", "result")
    blocks = _at(article, "content_state", "blocks")
    if not isinstance(blocks, list):
        raise XArticleError(READ_MESSAGE)
    entities = _entities(_at(article, "content_state", "entity_map"))
    pieces: list[Piece] = []
    length, incomplete = 0, False
    for block in blocks:
        made, missing = _block(block, entities)
        incomplete = incomplete or missing
        for piece in made:
            length += len(piece.text)
            if length > TEXT_MAX:  # counted as it goes: many blocks may name one long entity
                raise XArticleError(READ_MESSAGE)
            pieces.append(piece)
    if not pieces:
        raise XArticleError(READ_MESSAGE)
    name = _at(post, "core", "user_results", "result", "core", "name")
    author = clean_line(name)[:AUTHOR_MAX].rstrip() if isinstance(name, str) else ""
    given = _at(article, "title")
    title = clean_line(given)[:TITLE_MAX].rstrip() if isinstance(given, str) else ""
    title = title or (f"X Article by {author}" if author else "X Article")
    posted = _posted(_at(article, "metadata", "first_published_at_secs"))
    return Article(title, author, posted, tuple(pieces), incomplete)


def _entities(entity_map: object) -> dict[str, _Held]:
    """What each entity of X's map (a list of ``{"key", "value"}``) holds, by key. A block refers to a key by number, the
    map holds it as text. Each is read here, once, however many blocks name it."""
    found = {}
    for item in entity_map if isinstance(entity_map, list) else ():
        value = _at(item, "value")
        if isinstance(value, dict):
            found[_key(item)] = _held(value)
    return found


def _held(entity: dict) -> _Held:
    what = entity.get("type")
    if what == "MARKDOWN":
        markdown = _at(entity, "data", "markdown")
        if not isinstance(markdown, str):
            return _Held(missing=True)
        code = _code(markdown)
        return _Held(Piece("code", code) if code else None)
    if what == "MEDIA":  # the picture is left out; its caption is the author's words
        caption = _at(entity, "data", "caption")
        words = clean_line(caption) if isinstance(caption, str) else ""
        return _Held(Piece("text", f"Caption: {words}") if words else None,
                     missing=caption is not None and not isinstance(caption, str))
    return _Held(unknown=what not in _LEFT_OUT)


def _key(item: object) -> str:
    key = _at(item, "key")
    return str(key) if isinstance(key, (int, str)) else ""


def _block(block: object, entities: dict[str, _Held]) -> tuple[list[Piece], bool]:
    """The pieces of one block, its words first and then what its entities hold, and whether a part of it is missing.
    A block whose words or entity references cannot be read refuses the whole article."""
    text = _at(block, "text")
    named = block.get("entity_ranges", []) if isinstance(block, dict) else None
    if not isinstance(text, str) or not isinstance(named, list):
        raise XArticleError(READ_MESSAGE)
    kind = block.get("type")
    kind = (_KINDS.get(kind) or ("subheading" if kind.startswith("header-") else None)) if isinstance(kind, str) else None
    lines = [line for line in map(clean_line, text.split("\n")) if line]
    if kind in _ONE_PIECE and lines:
        lines = [" ".join(lines)]
    pieces = [Piece(kind or "text", line) for line in lines]  # no kind: ``atomic``, or one not known
    keys = list(dict.fromkeys(map(_key, named)))
    missing = kind is None and not lines and not keys
    for key in keys:
        held = entities.get(key, _Held(missing=True))
        if held.piece is not None:
            pieces.append(held.piece)
        missing = missing or held.missing or (held.unknown and not lines)
    return pieces, missing


def _code(markdown: str) -> str:
    """The code of a ``MARKDOWN`` entity: when the whole of it is one fenced block, what is inside; else (a table, several
    blocks) the whole as it is typed."""
    code = clean_code(markdown)
    lines = code.split("\n")
    opened = _OPENING_FENCE.match(lines[0])
    if opened is None or (opened[1][0] == "`" and "`" in lines[0][opened.end():]):
        return code
    closing = re.compile(r" {0,3}%s{%d,}[ \t]*" % (opened[1][0], len(opened[1])))
    closes = [number for number, line in enumerate(lines[1:], start=1) if closing.fullmatch(line)]
    return clean_code("\n".join(lines[1:-1])) if closes == [len(lines) - 1] else code


def _posted(seconds: object) -> str:
    """The first publishing day in UTC, written as an embed writes a date ("November 30, 2026"); empty when it is missing
    or not a sensible number."""
    if type(seconds) is not int or not 0 < seconds < _LAST_SECOND:
        return ""
    day = date(1970, 1, 1) + timedelta(days=seconds // 86400)
    return f"{_MONTHS[day.month - 1]} {day.day}, {day.year}"
