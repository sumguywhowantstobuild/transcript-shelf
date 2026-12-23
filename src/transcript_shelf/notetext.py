"""Reads a transcript note back as the words in it, for the Read panel, Copy all and Save as text.

``note_text`` takes a note the checker accepts and nothing else (a note that fails it, or cannot be read, gives
``None``). The front matter is read by the checker's own safe loader. The body is split into the blocks the writer
makes (``note.py``): the heading, the ``Source:`` line, a written X post's ``Posted:`` line and text, an X video's lead
blocks, the timed paragraphs, both ``[m:ss]`` and YouTube's linked ``[\\[m:ss\\]](url)`` shown as ``[m:ss]``, and an X
Article's headings, list items, quotes and code, each given as its words with its kind.

Only the escapes ``escape_body`` adds are undone, once, so a literal backslash or an entity-looking word comes out as it
was spoken. A block counts as the writer's only when escaping what was read gives back the very same line; any other
block (a hand edit that still passes the checker) is shown as the raw text of its lines, and nothing is dropped. Text
here is data from strangers: it is returned as strings and never interpreted.
"""

import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from transcript_shelf import checker, rules
from transcript_shelf.note import _article_blocks, _heading, clean_code, escape_body
from transcript_shelf.xarticle import Piece

MAX_BYTES = 8 * 1024 * 1024  # a note the tool writes is far smaller; a bigger file is not read

_ESCAPED = frozenset("\\`*_[]()#!|~=$%^")
_ENTITIES = (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"))
_LEADING_NUMBER = re.compile(r"(\d+)\\\.")
_FENCE = re.compile(r"`{3,}")
# The markers of an X Article's lines, as ``note._article_blocks`` writes them, and the kind of piece each one is.
_MARKER = re.compile(r"(## |### |- |> |[0-9]+\. )(.+)")
_PIECES = {"## ": "heading", "### ": "subheading", "- ": "bullet", "> ": "quote"}
_TIME = r"(\d+:\d{2}(?::\d{2})?)"
_PLAIN_TIME = re.compile(r"\[" + _TIME + r"\](?: (.*))?", re.DOTALL)
# YouTube's linked time, exactly as ``note._paragraph_line`` writes it (the address is built from the video id).
_LINKED_TIME = re.compile(r"\[\\\[" + _TIME + r"\\\]\]\(https://www\.youtube\.com/watch\?v=[A-Za-z0-9%._~-]*&t=\d+s\)"
                          r"(?: (.*))?", re.DOTALL)
BULLET = "•"


@dataclass(frozen=True)
class Block:
    time: str  # "[m:ss]" or "[h:mm:ss]" for a timed paragraph; "" for any other block
    text: str
    kind: str = ""  # of an X Article's block: "heading", "subheading", "item", "quote" or "code"
    mark: str = ""  # what stands before a list item ("•", "1.", "2." …) or a quote (">")


@dataclass(frozen=True)
class NoteText:
    title: str
    url: str  # "" for a note made from a dropped file with no link
    platform: str
    blocks: tuple[Block, ...]
    seconds: int | None = None  # the length the note says; 0 when it has none (a written X post)
    filed: date | None = None  # the day it was transcribed

    @property
    def timed(self) -> bool:
        """True when any block carries a time (a written X post has none)."""
        return any(block.time for block in self.blocks)


def note_text(path: Path) -> NoteText | None:
    """The note at ``path`` (which the caller has already taken through ``repo.note_path``), or None when it cannot be
    read or does not pass the checker."""
    text = _read(path)
    if text is None or checker.check_note(f"{path.parent.name}/{path.name}", text):
        return None
    fields, body = _split(text)
    if fields is None:
        return None
    title = fields["title"]
    url = fields.get("url") or ""
    seconds = fields.get("duration_seconds")
    return NoteText(title, url, fields["platform"], _blocks(body, title, url),
                    seconds if isinstance(seconds, int) else None, rules.as_date(fields.get("transcribed")))


def block_line(block: Block) -> str:
    """A block as its text line: the time, or a list item's or a quote's mark, first when it has one."""
    lead = block.time or block.mark
    return f"{lead} {block.text}".strip() if lead else block.text


def same_list(before: Block, block: Block) -> bool:
    """Whether ``block`` is the next item of the list ``before`` is in (a number 1 starts a new one)."""
    if before.kind != "item" or block.kind != "item":
        return False
    return before.mark == block.mark == BULLET or (BULLET not in (before.mark, block.mark) and block.mark != "1.")


def body_text(note: NoteText) -> str:
    """The blocks, a blank line between them (the items of one list are on following lines): what the Read panel shows (the
    title is in its bar, the link in its rail)."""
    out: list[str] = []
    for index, block in enumerate(note.blocks):
        if index:
            out.append("\n" if same_list(note.blocks[index - 1], block) else "\n\n")
        out.append(block_line(block))
    return "".join(out)


def plain_text(note: NoteText) -> str:
    """The one text: the title, the ``Source:`` line when there is a link, then ``body_text``; ``\\n`` line ends."""
    head = "\n".join([note.title] + ([f"Source: {note.url}"] if note.url else []))
    return f"{head}\n\n{body_text(note)}" if note.blocks else head


def export_text(note: NoteText) -> str:
    """``plain_text`` with Windows line ends (so Notepad shows the lines right): the exact string Copy all puts on the
    clipboard and Save as text writes (UTF-8, no byte order mark)."""
    return plain_text(note).replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")


def unescape_body(line: str) -> str:
    """Undo ``note.escape_body`` once: the backslash before each character it escapes, the entities for ``& < >``, and
    the backslash it puts before a leading ``-``, ``+`` or ``12.``."""
    out: list[str] = []
    i = 0
    if line.startswith(("\\-", "\\+")):
        out.append(line[1])
        i = 2
    else:
        number = _LEADING_NUMBER.match(line)
        if number:
            out.append(number[1] + ".")
            i = number.end()
    while i < len(line):
        char = line[i]
        if char == "\\" and i + 1 < len(line) and line[i + 1] in _ESCAPED:
            out.append(line[i + 1])
            i += 2
            continue
        if char == "&":
            entity = next(((name, plain) for name, plain in _ENTITIES if line.startswith(name, i)), None)
            if entity is not None:
                out.append(entity[1])
                i += len(entity[0])
                continue
        out.append(char)
        i += 1
    return "".join(out)


def _read(path: Path) -> str | None:
    try:
        with open(path, "rb") as handle:
            data = handle.read(MAX_BYTES + 1)
    except OSError:
        return None
    if len(data) > MAX_BYTES:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _split(text: str) -> tuple[dict | None, str]:
    """The front matter fields and the body after its closing line, with ``\\n`` line ends (the checker reads the same
    way, so a note it accepted has both)."""
    block, _problem = checker._front_matter(text)
    if block is None:
        return None, ""
    fields, _problem = checker._read(block)
    if fields is None:
        return None, ""
    text = text.removeprefix("﻿").replace("\r\n", "\n").replace("\r", "\n")
    rest = text[4 + len(block):]  # "\n---" and what follows it
    rest = rest.removeprefix("\n---").removeprefix("\n")
    return fields, rest


def _blocks(body: str, title: str, url: str) -> tuple[Block, ...]:
    """The body's blocks (runs of lines between blank lines, and code to its closing line), the heading and the
    ``Source:`` line left out when they are the writer's own for this title and link."""
    lines = _groups(body.split("\n"))
    if lines and lines[0] == [f"# {escape_body(_heading(title))}"]:
        lines.pop(0)
    if url and lines and lines[0] == [f"Source: <{url}>"]:
        lines.pop(0)
    return tuple(block for group in lines for block in _article_block(group) or [_block(group)])


def _groups(lines: list[str]) -> list[list[str]]:
    """Runs of lines between blank lines. Code the writer fenced is one run with its fence, blank lines and all."""
    groups: list[list[str]] = [[]]
    at = 0
    while at < len(lines):
        line = lines[at]
        if not groups[-1] and _FENCE.fullmatch(line):
            end = _code_end(lines, at)
            if end:
                groups[-1] = lines[at:end]
                groups.append([])
                at = end
                continue
        if line.strip():
            groups[-1].append(line)
        elif groups[-1]:
            groups.append([])
        at += 1
    return [group for group in groups if group]


def _code_end(lines: list[str], start: int) -> int:
    """The line after the closing fence of the code that opens at ``start``; 0 when it never closes, or when the writer
    would not have written these lines (then they are read as any others)."""
    try:
        end = lines.index(lines[start], start + 1) + 1
    except ValueError:
        return 0
    code = "\n".join(lines[start + 1:end - 1])
    alone = end == len(lines) or not lines[end].strip()
    return end if alone and _is_the_writers(code, lines[start:end]) else 0


def _is_the_writers(code: str, lines: list[str]) -> bool:
    """Whether ``lines`` are what the writer makes of ``code`` (it cleans code first, so a tab or a blank end is not its)."""
    return bool(code) and clean_code(code) == code and _written(Piece("code", code)) == lines


def _written(*pieces: Piece) -> list[str]:
    """The lines the writer makes of ``pieces`` when they make one run of lines."""
    blocks = _article_blocks(pieces)
    return blocks[0].split("\n") if len(blocks) == 1 else []


def _article_block(lines: list[str]) -> list[Block]:
    """The blocks of an X Article's heading, list, quote or code, or none when these are not the writer's lines for one."""
    if len(lines) > 2 and _FENCE.fullmatch(lines[0]) and lines[-1] == lines[0]:
        code = "\n".join(lines[1:-1])
        return [Block("", code, "code")] if _is_the_writers(code, lines) else []
    found = [_MARKER.fullmatch(line) for line in lines]
    if not all(found):
        return []
    pieces = [Piece(_PIECES.get(match[1], "number"), unescape_body(match[2])) for match in found if match]
    if _written(*pieces) != lines:
        return []
    marks = {"bullet": BULLET, "quote": ">"}
    return [Block("", piece.text, "item" if piece.kind in ("bullet", "number") else piece.kind,
                  f"{number}." if piece.kind == "number" else marks.get(piece.kind, ""))
            for number, piece in enumerate(pieces, start=1)]


def _block(lines: list[str]) -> Block:
    raw = Block("", "\n".join(lines))
    if len(lines) != 1:
        return raw
    line = lines[0]
    found = _PLAIN_TIME.fullmatch(line) or _LINKED_TIME.fullmatch(line)
    time, escaped = (f"[{found[1]}]", found[2] or "") if found else ("", line)
    text = unescape_body(escaped)
    # The writer's block only when writing the words again gives this very line (so a line with a live ``**`` or ``<b>``,
    # or a double space, is not the writer's and is kept as it stands).
    if escape_body(text) != escaped:
        return raw
    return Block(time, text)
