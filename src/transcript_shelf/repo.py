"""Filing a note: finding an earlier one, writing without replacing, and the folder boundary.

The notes go into the transcripts folder (``settings.transcripts``), kept as a plain folder or as a git library
(``settings.keep_as``). Four guards:

* ``write_new`` never replaces a file: it writes a temporary file and ``os.link``s it to the final name, which
  fails when that name exists, so a note that is already there keeps its bytes.
* The note is checked by ``checker.check_note`` before it is written (the worker does that, step ``check``), so a
  note the rules refuse never reaches the folder. The rules are ``rules.py``'s: the tool has no other copy.
* ``repo_problem`` keeps notes inside the real transcripts folder. In both modes the folder must exist, hold the marker
  file ``.study-transcriber-repo`` as a regular file at its top (not a link, not a folder, not one in a parent), accept
  a file (made exclusively under a random name: a file that is there is never touched) and accept a hard link (a note is
  published with ``os.link``, which FAT32 and exFAT drives refuse). In library mode it also requires the folder to be the
  top folder of its own git repo (so a sub-folder, or a path that leads into another repo, is refused); in folder mode no
  git program is run at all, and the folder may sit inside another repo or a synced folder. Paths are compared after
  links and junctions are resolved.
* ``note_path`` is the one way from a note's relative path to its file: the shape ``<platform>/<name>.md``, no link or
  junction in any part, and a real place inside the folder's real place.
"""

import os
import re
import secrets
import sys
from collections.abc import Callable
from pathlib import Path

from transcript_shelf import checker, rules
from transcript_shelf.names import safe_id
from transcript_shelf.note import clean_line, safe_url, yaml_text
from transcript_shelf.proc import Result, run
from transcript_shelf.settings import Settings

MARKER = ".study-transcriber-repo"  # a fixed format label, not the product's name: every library made before the rename has it
_GIT_SECONDS = 30
_HEAD_BYTES = 8192  # the front matter is far smaller; only the top of a note is read to find its id
_ESCAPE = re.compile(r'\\(["\\]|x3c)')  # the escapes of a quoted value that ``note.yaml_text`` writes
# Said after "The transcripts folder at <path> cannot be written to" when Windows refused the write and its ransomware
# protection is on: that protection blocks programs it does not know from Documents, Pictures, Music and Videos, and a
# new Transcript Shelf is one (Task 19 live check, Defender event 1123). ``notices`` gives the steps to allow it.
BLOCKED_BY_PROTECTION = ": Windows' ransomware protection (Controlled folder access) is blocking Transcript Shelf there."
# Where a person allows a program through that protection, in Windows Security's own words (said by the notice and by setup).
ALLOW_PATH = ("Windows Security, then Virus & threat protection, then Manage ransomware protection, then Allow an app "
              "through Controlled folder access")


def app_program_path() -> Path | None:
    """The installed window program, ``TranscriptShelf.exe`` beside the running one, for the person to paste into Windows
    Security's Browse all apps; None when run from the source (there is no program of its own to allow)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / "TranscriptShelf.exe"
    return None
_PROTECTION_KEY = r"SOFTWARE\Microsoft\Windows Defender\Windows Defender Exploit Guard\Controlled Folder Access"
_PROTECTION_POLICY_KEY = (r"SOFTWARE\Policies\Microsoft\Windows Defender\Windows Defender Exploit Guard"
                          r"\Controlled Folder Access")
_PROBE_PREFIX = ".write-probe-"
_PROBE_TRIES = 8  # random names tried before giving up (a name that is taken is never touched, so another is tried)
NO_HARD_LINKS = ("Notes can't be saved on this drive (it doesn't support the way the tool saves files safely). "
                 "Pick a folder on your main drive.")
# A note's path in the folder: a platform folder, then a file name that is one part, ends in .md and holds nothing Windows
# gives a second meaning (a drive or stream colon, a backslash, a wildcard, a control character).
_NOTE_SHAPE = re.compile("(?:" + "|".join(rules.PLATFORMS) + r')/[^/\\:*?"<>|\x00-\x1f]+\.md')


def note_path(root: Path, rel: str) -> Path | None:
    """The file a note's relative path names inside ``root``, or None. The path must be ``<platform>/<name>.md`` (a known
    platform, one file name, no ``..``); the platform folder and the file must not be a link or junction (judged from the
    entries themselves, before anything they point to is looked at); and the place the path really leads to must be inside
    the real place of ``root``. The file need not exist yet. Every stored note path goes through here on its way to a
    file."""
    if not isinstance(rel, str) or _NOTE_SHAPE.fullmatch(rel) is None:
        return None
    platform, _, name = rel.partition("/")
    folder = root / platform
    path = folder / name
    if _is_link(folder) or _is_link(path):
        return None
    try:
        return path if Path(os.path.realpath(path)).is_relative_to(Path(os.path.realpath(root))) else None
    except (OSError, ValueError):
        return None


def find_existing(repo: Path, platform: str, video_id: str) -> Path | None:
    """The note already filed for this video: a file ``<platform>/*-<safe id>.md`` whose front matter
    ``video_id`` is this id (two ids can share a safe id, so the name alone is not enough). As ``find_by_url``, a platform
    folder or a note that is a link or junction is skipped without being listed, opened or resolved, and so is anything
    that leads outside the folder."""
    wanted = clean_line(video_id) or "(unknown)"
    try:
        real_repo = Path(os.path.realpath(repo))
    except (OSError, ValueError):
        return None
    folder = repo / platform
    if _is_link(folder) or not _stays_inside(folder, real_repo):
        return None
    try:
        candidates = sorted(folder.glob(f"*-{safe_id(video_id)}.md"))
    except OSError:
        return None
    for path in candidates:
        if (not _is_link(path) and _stays_inside(path, real_repo) and path.is_file()
                and _front_matter_value(path, "video_id") == wanted):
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
        # One pass, so the escapes ``note.yaml_text`` writes never read into each other.
        return _ESCAPE.sub(lambda found: "<" if found[1] == "x3c" else found[1], value[1:-1])
    if len(value) >= 2 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    return value


def write_new(path: Path, text: str) -> None:
    """Write ``text`` (UTF-8, ``\\n`` line ends) to ``path``, which must not exist: it goes to a temporary file first,
    made exclusively under a fresh random name (``<name>.tmp-<random>``; a file that is already under a name is never
    opened, truncated or deleted, whoever made it), and is linked to the final name, which fails if the name is taken.
    Raises ``FileExistsError`` for a taken final name, and ``OSError`` when no free temporary name was found; the
    temporary file this call made is always removed, and nothing else."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp: Path | None = None
    try:
        for _ in range(_PROBE_TRIES):
            candidate = path.with_name(f"{path.name}.tmp-{secrets.token_hex(8)}")
            try:
                handle = open(candidate, "xb")
            except FileExistsError:
                continue
            temp = candidate
            break
        else:
            raise OSError("no free temporary file name")
        with handle:
            handle.write(text.encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.link(temp, path)
    finally:
        if temp is not None:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass


def repo_problem(settings: Settings, git: Callable[..., Result] = run) -> str | None:
    """Why notes cannot be filed in the transcripts folder, in plain words; None when they can. Checked before anything
    is written. A folder (``keep_as`` "folder") is checked without any git call: it exists, holds the marker file as a
    regular file at its top, accepts a file and accepts a hard link. A library also has to be the top folder of its own git
    repo."""
    if settings.keep_as == "folder":
        return _folder_problem(settings.transcripts)
    return _library_problem(settings.transcripts, git)


def _folder_problem(folder: Path) -> str | None:
    here = f"The transcripts folder at {folder}"
    if not folder.is_dir():
        return f"The transcripts folder was not found at {folder}."
    if not _is_regular_file(folder / MARKER):
        return f"{here} is not a transcripts folder (no {MARKER} file)."
    return _probe_problem(folder, here)


def _library_problem(folder: Path, git: Callable[..., Result]) -> str | None:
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
    if not _is_regular_file(folder / MARKER):
        return f"{here} is not a transcripts repo (no {MARKER} file)."
    return _probe_problem(folder, here)


def _is_regular_file(path: Path) -> bool:
    """A plain file that is not a link (judged from the entry itself): a marker that is a folder, a link to a file somewhere
    else or anything else does not count."""
    return not _is_link(path) and path.is_file()


def _probe_problem(folder: Path, here: str) -> str | None:
    """None when a file can be made in ``folder`` and linked, else why not in plain words. The file is made exclusively
    under a random name, so a file that is there is never opened, changed or removed; the link is made to a second random
    name (``os.link`` fails for a name that is taken); and only the file or files this call made are removed."""
    made: list[Path] = []
    try:
        source = _make_probe_file(folder)
        if source is None:
            return f"{here} cannot be written to."
        made.append(source)
        target = _link_probe_file(folder, source)
        if target is None:
            return NO_HARD_LINKS
        made.append(target)
        return None
    except OSError as error:  # the file could not be made (the link's own failure is told apart in ``_link_probe_file``)
        blocked = refused_in(error, folder) and ransomware_protection_on()
        return f"{here} cannot be written to{BLOCKED_BY_PROTECTION if blocked else '.'}"
    finally:
        for path in made:
            try:
                path.unlink()
            except OSError:
                pass


def refused_in(error: OSError, place: Path) -> bool:
    """Whether making something in ``place`` failed because Windows refused it, the way its ransomware protection does:
    access denied, or "not found" although ``place`` is there (how Controlled folder access answers an unknown program,
    shown by a probe exe on 2026-11-28; tests that raised access denied had missed it). A place that is gone is no
    refusal."""
    if isinstance(error, PermissionError):
        return True
    return isinstance(error, FileNotFoundError) and os.path.isdir(place)


def ransomware_protection_on() -> bool:
    """Whether Windows' ransomware protection (Controlled folder access) blocks unknown programs: its setting, or a policy
    that sets it, is 1 (block); 2 is audit only (nothing is blocked). Read only, without administrator rights; any fault in
    reading counts as not on, so the plain "cannot be written to" is said."""
    try:
        import winreg
    except ImportError:
        return False
    for key in (_PROTECTION_POLICY_KEY, _PROTECTION_KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as opened:
                value, kind = winreg.QueryValueEx(opened, "EnableControlledFolderAccess")
        except OSError:
            continue
        if kind == winreg.REG_DWORD:
            return value == 1
    return False


def _make_probe_file(folder: Path) -> Path | None:
    for _ in range(_PROBE_TRIES):
        path = folder / f"{_PROBE_PREFIX}{secrets.token_hex(8)}"
        try:
            with open(path, "xb"):
                pass
        except FileExistsError:
            continue  # taken: left as it is, another name is tried
        return path
    return None


def _link_probe_file(folder: Path, source: Path) -> Path | None:
    """A hard link to ``source`` under a new random name; None when the drive does not make hard links."""
    for _ in range(_PROBE_TRIES):
        path = folder / f"{_PROBE_PREFIX}{secrets.token_hex(8)}"
        try:
            os.link(source, path)
        except FileExistsError:
            continue
        except OSError:
            return None
        return path
    return None


def _real(path: Path) -> str:
    """The path with links and junctions resolved, as a case-folded string to compare."""
    return os.path.normcase(os.path.realpath(path))
