"""Filing a note: finding an earlier one, writing without replacing, and the repo boundary.

The notes go into the transcripts repo (``settings.transcripts``). Three guards:

* ``write_new`` never replaces a file: it writes a temporary file and ``os.link``s it to the final name, which
  fails when that name exists, so a note that is already there keeps its bytes.
* The note is checked by ``checker.check_note`` before it is written (the worker does that, step ``check``), so a
  note the rules refuse never reaches the repo. The rules are ``rules.py``'s: the tool has no other copy.
* ``repo_problem`` keeps notes inside the real transcripts repo: the folder must exist, be the top folder of its
  own git repo (so a sub-folder, or a path that leads into another repo, is refused), hold the marker file
  ``.study-transcriber-repo`` (so a repo that is not a transcripts repo is refused), and accept a file. Paths are
  compared after links and junctions are resolved.
"""

import os
from collections.abc import Callable
from pathlib import Path

from study_transcriber import checker, rules
from study_transcriber.names import safe_id
from study_transcriber.note import clean_line, safe_url, yaml_text
from study_transcriber.proc import Result, run
from study_transcriber.settings import Settings

MARKER = ".study-transcriber-repo"
_GIT_SECONDS = 30
_HEAD_BYTES = 8192  # the front matter is far smaller; only the top of a note is read to find its id
_PROBE_NAME = ".write-probe-{pid}"


def find_existing(repo: Path, platform: str, video_id: str) -> Path | None:
    """The note already filed for this video: a file ``<platform>/*-<safe id>.md`` whose front matter
    ``video_id`` is this id (two ids can share a safe id, so the name alone is not enough)."""
    wanted = clean_line(video_id) or "(unknown)"
    try:
        candidates = sorted((repo / platform).glob(f"*-{safe_id(video_id)}.md"))
    except OSError:
        return None
    for path in candidates:
        if path.is_file() and _front_matter_value(path, "video_id") == wanted:
            return path
    return None


def find_by_url(repo: Path, platform: str, url: str) -> Path | None:
    """The note already filed under this address: a note in ``<platform>/`` whose front matter ``url`` is this
    address, written the way a note stores it (its characters made safe). For a file filed under a link whose
    details could not be read, which has an id of its own and so only its address to be known by. An empty address
    matches nothing."""
    wanted = clean_line(safe_url(url))
    if not wanted:
        return None
    # As ``existing_tags`` does: a platform folder or a note that is a link or junction is skipped without being
    # listed, opened or resolved (so a link to a network share starts no network access), and so is anything that leads
    # outside the repo: what is found is always a note of this repo.
    try:
        real_repo = Path(os.path.realpath(repo))
    except (OSError, ValueError):
        return None
    folder = repo / platform
    if _is_link(folder) or not _stays_inside(folder, real_repo):
        return None
    try:
        candidates = sorted(folder.glob("*.md"))
    except OSError:
        return None
    for path in candidates:
        if (not _is_link(path) and _stays_inside(path, real_repo) and path.is_file()
                and _front_matter_value(path, "url") == wanted):
            return path
    return None


def existing_tags(repo: Path) -> list[str]:
    """The sorted, unique tags in the front matter of the notes in the platform folders, for the add box's
    completions. Only the top of each note is read, with the checker's safe reading of front matter (no anchors,
    no code, a depth limit); only tags Obsidian accepts are kept; a note that cannot be read is skipped, and a missing
    folder gives nothing. A platform folder or a note that is a link or junction is skipped without being opened or
    resolved (so a link to a network share starts no network access), and so is anything that leads outside the repo."""
    found: set[str] = set()
    try:
        real_repo = Path(os.path.realpath(repo))
    except (OSError, ValueError):
        return []
    for platform in rules.PLATFORMS:
        folder = repo / platform
        if _is_link(folder) or not _stays_inside(folder, real_repo):
            continue
        try:
            paths = sorted(folder.glob("*.md"))
        except OSError:
            continue
        for path in paths:
            if not _is_link(path) and _stays_inside(path, real_repo):
                found.update(_note_tags(path))
    return sorted(found)


def _is_link(path: Path) -> bool:
    """A symbolic link or junction, judged from the entry itself (nothing it points to is looked at)."""
    return os.path.islink(path) or os.path.isjunction(path)


def _stays_inside(path: Path, real_repo: Path) -> bool:
    """Whether ``path``, resolved, is inside the repo. Only called on a path that is not itself a link."""
    try:
        return Path(os.path.realpath(path)).is_relative_to(real_repo)
    except (OSError, ValueError):
        return False


def _note_tags(path: Path) -> list[str]:
    try:
        if not path.is_file():
            return []
        with path.open("rb") as handle:
            head = handle.read(_HEAD_BYTES).decode("utf-8-sig", errors="replace")
    except OSError:
        return []
    block, _ = checker._front_matter(head)  # None when the closing line is not in what was read
    if block is None:
        return []
    meta, _ = checker._read(block)
    tags = meta.get("tags") if meta else None
    return [tag for tag in tags if rules.obsidian_tag(tag)] if isinstance(tags, list) else []


def _front_matter_value(path: Path, name: str) -> str | None:
    """The value of ``name`` in the note's front matter, as plain text. Reads the top of the file only. Quoted
    (as the tool writes it) or bare (as Obsidian's property editor may rewrite it)."""
    try:
        with path.open("rb") as handle:
            head = handle.read(_HEAD_BYTES).decode("utf-8-sig", errors="replace")
    except OSError:
        return None
    lines = head.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            return None
        key, sep, value = line.partition(":")
        if sep and key.strip() == name:
            return _unquote(value.strip())
    return None


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    return value


def write_new(path: Path, text: str) -> None:
    """Write ``text`` (UTF-8, ``\\n`` line ends) to ``path``, which must not exist: it goes to
    ``<name>.tmp-<pid>`` first and is linked to the final name, which fails if the name is taken. Raises
    ``FileExistsError`` for a taken name; the temporary file is always removed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.tmp-{os.getpid()}")
    try:
        temp.unlink(missing_ok=True)  # a leftover under this name may be linked to a note: never write through it
        with temp.open("wb") as handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temp, path)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def repo_problem(settings: Settings, git: Callable[..., Result] = run) -> str | None:
    """Why notes cannot be filed in the transcripts repo, in plain words; None when they can. Checked before
    anything is written: the folder exists, is the top folder of its own git repo, holds the marker file, and
    accepts a file."""
    folder = settings.transcripts
    here = f"The transcripts folder at {folder}"
    if not folder.is_dir():
        return f"The transcripts folder was not found at {folder}."
    real = _real(folder)
    try:
        result = git(["git", "rev-parse", "--show-toplevel"], env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
                     cwd=folder, timeout=_GIT_SECONDS)
    except OSError:
        return f"{here} could not be checked because git could not be run."
    top = result.out.strip()
    if result.code != 0 or not top:
        return f"{here} is not a git repository."
    if _real(Path(top)) != real:
        return f"{here} is not the top folder of its git repository."
    if not (folder / MARKER).is_file():
        return f"{here} is not a transcripts repo (no {MARKER} file)."
    probe =folder / _PROBE_NAME.format(pid=os.getpid())
    try:
        probe.write_bytes(b"")
        probe.unlink()
    except OSError:
        return f"{here} cannot be written to."
    return None


def _real(path: Path) -> str:
    """The path with links and junctions resolved, as a case-folded string to compare."""
    return os.path.normcase(os.path.realpath(path))
