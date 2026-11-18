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

from study_transcriber.names import safe_id
from study_transcriber.note import clean_line, yaml_text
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
