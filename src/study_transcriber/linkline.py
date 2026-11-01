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

COMMANDS = ("retry", "clear", "quit")


@dataclass(frozen=True)
class Entry:
    url: str
    topic: str


@dataclass(frozen=True)
class Refusal:
    text: str
    reason: str


@dataclass(frozen=True)
class Command:
    name: str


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
    if lowered in COMMANDS:
        return Command(lowered)
    # Any whitespace may separate the link from the topic.
    parts = stripped.split(maxsplit=1)
    url = parts[0]
    rest = parts[1] if len(parts) > 1 else ""
    if not valid_link(url):
        return Refusal(stripped, "not a link")
    topic = normalise_topic(rest)
    if topic.startswith("-"):
        return Refusal(stripped, "the topic starts with a dash")
    if "://" in topic:
        return Refusal(stripped, "the topic looks like a link")
    return Entry(url, topic)


def topic_tag(topic: str) -> str:
    """The Obsidian tag for a topic: letters, digits, _, - and / only, never all digits."""
    tag = normalise_topic(topic).replace(" ", "-").replace("+", "plus").replace("#", "sharp")
    tag = re.sub(r"[^a-z0-9_/-]", "", tag).strip("-")
    if not tag:
        return "topic-untitled"
    if tag.isascii() and tag.isdigit():
        return f"topic-{tag}"
    return tag
