"""The tool's own note checker: ``check_note`` for a note the worker is about to write, ``check_file`` for a note in
the transcripts repo, and ``python -m study_transcriber.checker [--root <repo>] <rel>`` for sessions and by hand.

A note's text comes from strangers (a title, a creator, a caption), so reading it is built to be safe first:

* The path is tested as text and only the shape the tool writes is accepted (``<platform>/<YYYY-MM-DD>-<name>.md``);
  a path that could leave the repo is refused before anything is looked at.
* Only the first ``---`` block is read, no more than ``FRONT_MATTER_MAX`` characters of it, and nesting past
  ``_MAX_DEPTH`` levels is refused as unreadable (PyYAML reads deep brackets in more than linear time).
* The block is read by a PyYAML safe loader, which builds plain data only (the lines of ``constructor.py`` that
  make that true are named at ``_LOADER``). Anchors and aliases are refused before anything is built, so an alias
  bomb is a refusal and not a cost.
* ``check_note`` never raises, and a problem is never made of the stranger's own text: a YAML error is named by
  its line number only.

The rules themselves are in ``rules.py``.
"""

import datetime
import os
import re
import sys
from pathlib import Path

import yaml

from study_transcriber import rules
from study_transcriber.settings import SettingsError, home_dir, load_settings

FRONT_MATTER_MAX = 65536  # characters in the front matter block
_MAX_DEPTH = 10  # the tool writes a mapping that holds a list: two levels. Deeper is refused as unreadable.

# PyYAML 6.0.3, yaml/constructor.py: "no code runs from front matter" is true because of what a SafeConstructor
# (the base of both SafeLoader and CSafeLoader) is made of:
#   * lines 431-477 register constructors for the YAML core tags only (null, bool, int, float, binary, timestamp,
#     omap, pairs, set, str, seq, map), each of which builds a plain value;
#   * lines 479-480, ``SafeConstructor.add_constructor(None, SafeConstructor.construct_undefined)``, send every
#     other tag (``!!python/object/apply:...``, ``!!python/object/new:...``, ``!!python/name:...`` and the rest)
#     to ``construct_undefined`` (lines 426-429), which only raises ``ConstructorError``;
#   * the ``python/...`` constructors are added to ``FullConstructor`` (line 482 on) and ``UnsafeConstructor``
#     (line 713 on), which a SafeLoader does not inherit.
# ``tests/test_checker.py`` fails if this is changed to ``yaml.Loader`` or ``yaml.UnsafeLoader``.
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

_PATH_ESCAPE = "the note's path must stay inside the transcripts repo"
_PATH_SHAPE = "the note's path must be <platform>/<YYYY-MM-DD>-<name>.md"
_PATH = re.compile("(" + "|".join(rules.PLATFORMS) + r")/([0-9]{4})-([0-9]{2})-([0-9]{2})-[A-Za-z0-9_-]+\.md")
_USAGE = "usage: python -m study_transcriber.checker [--root <transcripts repo>] <rel>"


def check_note(rel: str, text: str) -> list[str]:
    """The problems with the note at ``rel`` in the transcripts repo whose full text is ``text``, in order and
    without the path in front; empty when it is valid. Only text is looked at: nothing is read from or written
    to disk, and no input makes it raise."""
    if _escapes(rel):
        return [_PATH_ESCAPE]
    problems: list[str] = []
    folder = _folder_of(rel)
    if folder is None:
        problems.append(_PATH_SHAPE)

    block, problem = _front_matter(text)
    if block is None:
        return problems + [problem]
    meta, problem = _read(block)
    if meta is None:
        return problems + [problem]

    problems.extend(rules.check(meta))
    platform = meta.get("platform")
    if folder is not None and isinstance(platform, str) and platform in rules.PLATFORMS and platform != folder:
        problems.append("platform must match the note's folder")
    return problems


def check_file(repo: Path, rel: str) -> list[str]:
    """``check_note`` for the note at ``rel`` in ``repo``, read from disk. A path that leads out of the repo (links
    and junctions followed) is refused without reading anything."""
    path = inside(repo, rel)
    if path is None:
        return [_PATH_ESCAPE]
    if not path.is_file():
        return ["the note was not found"]
    try:
        data = path.read_bytes()
    except OSError:
        return ["the note could not be read"]
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return ["the note is not UTF-8 text"]
    return check_note(rel, text)


def _escapes(rel: str) -> bool:
    """True when ``rel`` could name something outside the repo: empty, rooted, holding a backslash, a colon or NUL,
    or having an empty, ``.`` or ``..`` part. Nothing is cleaned up first."""
    if not rel or rel.startswith("/") or any(char in rel for char in "\\:\x00"):
        return True
    return any(part in ("", ".", "..") for part in rel.split("/"))


def _folder_of(rel: str) -> str | None:
    """The platform folder when ``rel`` is exactly ``<platform>/<real date>-<name>.md``; else None."""
    match = _PATH.fullmatch(rel)
    if match is None:
        return None
    try:
        datetime.date(int(match[2]), int(match[3]), int(match[4]))
    except ValueError:
        return None
    return match[1]


def inside(repo: Path, rel: str) -> Path | None:
    """Where ``rel`` really is (links and junctions followed) when that is inside ``repo``; else None. The path
    need not exist yet: a folder that is a junction out of the repo is followed all the same. The worker uses this
    before it writes."""
    if _escapes(rel):
        return None
    try:
        path = (repo / rel).resolve()
        return path if path.is_relative_to(repo.resolve()) else None
    except (OSError, ValueError, RuntimeError):
        return None


def _front_matter(text: str) -> tuple[str | None, str]:
    """The text between the first line, ``---``, and the next line that is exactly ``---``; or None and why not."""
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.startswith("---\n"):
        return None, "front matter is missing"
    end = text.find("\n---\n", 3)
    if end == -1 and len(text) >= 7 and text.endswith("\n---"):
        end = len(text) - 4  # the closing line is the last, with no line break after it
    if end == -1:
        return None, "front matter is missing"
    block = text[4:end]
    if len(block) > FRONT_MATTER_MAX:
        return None, "front matter is too long"
    return block, ""


def _read(block: str) -> tuple[dict | None, str]:
    """The front matter as a dict (an empty block is an empty one), or None and why not."""
    try:
        depth = 0
        for event in yaml.parse(block, Loader=_LOADER):
            if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
                return None, "front matter must not use YAML anchors or aliases"
            if isinstance(event, (yaml.SequenceStartEvent, yaml.MappingStartEvent)):
                depth += 1
                if depth > _MAX_DEPTH:  # reading deeper costs more than the whole limit is worth: stop here
                    return None, _not_valid(event.start_mark)
            elif isinstance(event, (yaml.SequenceEndEvent, yaml.MappingEndEvent)):
                depth -= 1
        meta = yaml.load(block, Loader=_LOADER)
    except Exception as error:  # YAMLError, a date that cannot exist (ValueError), too deep, too big: all one answer
        return None, _not_valid(getattr(error, "problem_mark", None))
    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        return None, "front matter must be a mapping of fields"
    return meta, ""


def _not_valid(mark) -> str:
    """The one answer for front matter that cannot be read, with the line of the note file when YAML says where
    (the front matter starts on file line 2, under the first ``---``, so YAML's line 0 is line 2). Never the
    error's own words: they quote the stranger's text."""
    line = getattr(mark, "line", None)
    return "front matter is not valid YAML" + (f" (line {line + 2})" if isinstance(line, int) else "")


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    arguments = _arguments(argv)
    if arguments is None:
        print(_USAGE, file=sys.stderr)
        return 2
    root, rel = arguments
    if root is None:
        try:
            repo = load_settings(home_dir(os.environ), os.environ).transcripts
        except SettingsError as error:
            print(error, file=sys.stderr)
            return 2
    else:
        repo = Path(root)
        if not repo.is_dir():
            print("--root must be an existing folder", file=sys.stderr)
            return 2
    if inside(repo, rel) is None:
        print(f"{rel} must be a path inside the transcripts repo", file=sys.stderr)
        return 2
    problems = check_file(repo, rel)
    for problem in problems:
        print(f"{rel}: {problem}")
    return 1 if problems else 0


def _arguments(argv: list[str]) -> tuple[str | None, str] | None:
    """``(root or None, rel)`` from ``[--root <repo>] <rel>``, or None for any other shape."""
    root: str | None = None
    rel: str | None = None
    items = iter(argv)
    for item in items:
        if item == "--root":
            value = next(items, None)
            if root is not None or not value or value.startswith("-"):
                return None
            root = value
        elif item.startswith("-") or rel is not None:
            return None
        else:
            rel = item
    return None if rel is None else (root, rel)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
