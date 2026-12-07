"""The transcript rules: what a note's front matter must hold. This is the one home of these rules.

``check`` takes a parsed front matter (a ``dict``) and returns the problems, one text each and without the note's
path. ``checker.check_note`` reads the note and calls it before anything is written; nothing else holds a copy.
"""

import datetime
import re

PLATFORMS = ("tiktok", "facebook", "instagram", "youtube", "x", "other")
REVIEW_MARKS = ("new", "seen", "studied")

_TAG_RE = re.compile(r"[A-Za-z0-9_/-]+")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def as_date(value) -> datetime.date | None:
    """A ``date`` from a YAML date, or from a ``YYYY-MM-DD`` string; else None."""
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str) and _DATE_RE.fullmatch(value.strip()):
        try:
            return datetime.date.fromisoformat(value.strip())
        except ValueError:
            return None
    return None


def obsidian_tag(tag) -> bool:
    """A tag Obsidian accepts: only ASCII letters, digits, ``_``, ``-`` and ``/``, and not all digits."""
    return isinstance(tag, str) and _TAG_RE.fullmatch(tag) is not None and not tag.isdigit()


def _text(meta: dict, name: str, errors: list[str]) -> bool:
    value = meta.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        errors.append(f"{name} is required")
        return False
    if not isinstance(value, str):
        errors.append(f"{name} must be a one-line text value")
        return False
    if "\n" in value or "\r" in value:
        errors.append(f"{name} must be a single line")
        return False
    return True


def _text_problems(meta: dict, name: str) -> list[str]:
    problems: list[str] = []
    _text(meta, name, problems)
    return problems


def _date(meta: dict, name: str, errors: list[str]) -> None:
    if meta.get(name) is None:
        errors.append(f"{name} is required")
    elif as_date(meta[name]) is None:
        errors.append(f"{name} must be a date (YYYY-MM-DD)")


def _enum(meta: dict, name: str, allowed, errors: list[str]) -> bool:
    value = meta.get(name)
    if value is None:
        errors.append(f"{name} is required")
        return False
    if not isinstance(value, str) or value not in allowed:
        errors.append(f"{name} must be one of {', '.join(allowed)}")
        return False
    return True


def check(meta: dict) -> list[str]:
    """The problems with a transcript note's front matter; empty when it is valid."""
    errors: list[str] = []
    if meta.get("type") != "transcript":
        errors.append("type must be transcript")
    if meta.get("tags") is None:
        errors.append("tags is required")
    elif not isinstance(meta["tags"], list):
        errors.append("tags must be a list")
    _text(meta, "summary", errors)
    _date(meta, "updated", errors)

    _enum(meta, "platform", PLATFORMS, errors)
    # The url may be empty only for a note made from a file with no link: platform other and a good source_file.
    no_link = (meta.get("url") in (None, "") and meta.get("platform") == "other"
               and not _text_problems(meta, "source_file"))
    if not no_link and _text(meta, "url", errors) and not meta["url"].startswith("http"):
        errors.append("url must start with http")
    if meta.get("source_file") is not None:  # the file a note was made from (a recording dropped with no link)
        _text(meta, "source_file", errors)
    for name in ("title", "creator", "video_id"):
        _text(meta, name, errors)

    duration = meta.get("duration_seconds")
    if duration is None:
        errors.append("duration_seconds is required")
    elif not isinstance(duration, int) or isinstance(duration, bool) or duration < 0:
        errors.append("duration_seconds must be a whole number of 0 or more")

    _date(meta, "transcribed", errors)

    review_ok = _enum(meta, "review", REVIEW_MARKS, errors)
    if meta.get("review_on") is not None:
        _date(meta, "review_on", errors)
    elif review_ok and meta["review"] != "new":
        errors.append("review_on is required unless review is new")

    tags = meta.get("tags")
    if isinstance(tags, list) and not all(obsidian_tag(tag) for tag in tags):
        errors.append("tags must be valid Obsidian tags (letters, digits, _, -, /, not all digits)")
    return errors
