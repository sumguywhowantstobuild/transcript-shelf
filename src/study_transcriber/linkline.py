"""Rules for a pasted line: ``<link> [topic]``, or one of the commands.

A pasted line is outside input that later becomes program arguments, so the link
check is an allow-list: only the shapes a real link has pass, everything else is
refused. The patterns are linear (no nested repeats), so a long line cannot make
them hang.
"""

import re
from dataclasses import dataclass

# http:// or https://, then one or more printable ASCII characters (0x21 to 0x7e):
# no whitespace, no control characters, no non-ASCII. Browsers percent-encode links,
# so real links fit. The scheme comes first, so a link can never start with "-".
# re.ASCII keeps the case-insensitive match to ASCII letters: without it, U+017F (long s)
# would match the "s" of "https".
_LINK = re.compile(r"https?://[\x21-\x7e]+", re.IGNORECASE | re.ASCII)
_MAX_LINK_LENGTH = 2048

# remove, retry or clear, then (after one space or more) whatever was typed as the number. ASCII only, so a lookalike
# letter is not a command. The number itself is checked by the allow-list below: 1 to 4 ASCII digits, no leading zero.
_NUMBERED = re.compile(r"(remove|retry|clear)(?:[ ]+(.*))?", re.IGNORECASE | re.ASCII | re.DOTALL)
_NUMBER = re.compile(r"[1-9][0-9]{0,3}", re.ASCII)  # 1 to 9999
_NUMBER_REASON = "type {} and the number shown beside the link"


@dataclass(frozen=True)
class Entry:
    url: str
    topic: str
    again: bool = False  # ``<link> again [topic]``: file it even if it was deleted or needs you


@dataclass(frozen=True)
class Refusal:
    text: str
    reason: str


@dataclass(frozen=True)
class Command:
    name: str
    number: int | None = None  # the number shown beside a link, for ``remove N``, ``retry N``, ``clear N``


def valid_link(url: str) -> bool:
    """True for an http(s) link made only of printable ASCII, with no whitespace."""
    return len(url) <= _MAX_LINK_LENGTH and _LINK.fullmatch(url) is not None


def normalise_topic(raw: str) -> str:
    """Trim, collapse inner whitespace to one space, and lowercase."""
    return " ".join(raw.split()).lower()


def parse_line(text: str) -> Entry | Refusal | Command | None:
    """Turn one pasted line into an Entry, a Refusal, a Command, or None when blank."""
    stripped = text.strip()
    if not stripped:
        return None
    lowered = stripped.lower()
    if lowered == "quit":
        return Command(lowered)
    numbered = _NUMBERED.fullmatch(stripped)
    if numbered is not None:
        name = numbered.group(1).lower()
        argument = numbered.group(2)
        if argument is None:
            if name == "remove":  # remove has no "all" form: it needs the number
                return Refusal(stripped, _NUMBER_REASON.format(name))
            return Command(name)
        if _NUMBER.fullmatch(argument) is None:
            return Refusal(stripped, _NUMBER_REASON.format(name))
        return Command(name, int(argument))
    # Any whitespace may separate the link from the topic.
    parts = stripped.split(maxsplit=1)
    url = parts[0]
    rest = parts[1] if len(parts) > 1 else ""
    if not valid_link(url):
        return Refusal(stripped, "not a link")
    # "again" as the whole first word after the link marks the entry; the rest is the topic.
    again = False
    words = rest.split(maxsplit=1)
    if words and words[0].lower() == "again":
        again = True
        rest = words[1] if len(words) > 1 else ""
    topic = normalise_topic(rest)
    # The text after the link is a list of subjects split on commas; each part is checked on its own.
    for part in topic.split(","):
        part = part.strip()
        if part.startswith("-"):
            return Refusal(stripped, "the topic starts with a dash")
        if "://" in part:
            return Refusal(stripped, "the topic looks like a link")
    return Entry(url, topic, again)


def tags_from_text(text: str) -> list[str]:
    """The subject tags in the text after a link: split on commas, each part trimmed and lowercased, empty
    parts dropped, ``topic_tag`` per part, repeats dropped, order kept. Every tag is made only of
    ``a-z 0-9 _ / -`` and is never all digits, which is what the note check accepts."""
    tags: dict[str, None] = {}  # a dict keeps the order and drops repeats in one pass
    for part in text.split(","):
        part = normalise_topic(part)
        if part:
            tags.setdefault(topic_tag(part))
    return list(tags)


def topic_tag(topic: str) -> str:
    """The Obsidian tag for a topic: letters, digits, _, - and / only, never all digits."""
    tag = normalise_topic(topic).replace(" ", "-").replace("+", "plus").replace("#", "sharp")
    tag = re.sub(r"[^a-z0-9_/-]", "", tag).strip("-")
    if not tag:
        return "topic-untitled"
    if tag.isascii() and tag.isdigit():
        return f"topic-{tag}"
    return tag
