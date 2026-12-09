"""The ``tshelf`` command, for automations and sessions (Task 17; design 2026-11-20 section 6).

* ``tshelf add <link> [tags]`` and ``tshelf add --file <list>`` put links in the line with the source ``command``
  and return at once, whether the window is open or not. Every entry is read by the window's own parser (``linkline``) and
  answered in the window's own words (``progress.add_reply``); a window that is open is told ``refresh`` on its pipe and draws
  the rows now, a closed one finds them at its next start. No window or Qt widget is loaded.
* ``tshelf run <link> [tags] ...`` does the work and waits. It takes the tool lock (so it cannot run while the window is
  open), then files each link it was given, in order, with the worker the window uses and the window's own replies. It makes
  no git call in a plain folder, keeps the captions, uses the device the settings name and never switches it: a speech engine
  that cannot be used (exit code 30) is a failed link with the same message the window shows.
* ``tshelf check <rel> [--root <folder>]`` runs the note checker for sessions. The root is the folder with the marker
  file, found by walking up from the current folder, in either mode; ``rel`` must be a note path (``note_path``).

``tshelf --cleanup`` does nothing but say where to uninstall (end-of-plan review, 2026-12-02): the clean-up that removes the
key, the settings, the line and the engine is the uninstaller's own call, ``TranscriptShelf.exe --cleanup`` (``__main__.py``),
which has no console and is started in view so its boxes can be seen. The install folder is on the person's ``PATH``, so a
typed or scripted ``tshelf --cleanup`` must never delete anything; this module does not even import the clean-up.

While ``tshelf run`` works it holds the app's named mutex (``mutex.APP_MUTEX``), as the window does, so Inno Setup refuses
an upgrade or an uninstall underneath it. ``add`` and ``check`` are quick, hold no lock and do not hold it.

Exit codes: 0 all added or filed (already filed counts), 1 a link failed (``run``), 2 some input was not a link or a list
could not be used (the rest still goes through), 3 it cannot start now (the window is open, setup is not finished, something
is missing at start). What is printed is plain words: answers on standard output, one line for each entry; reasons and errors
on standard error. Text from outside (a title) is cleaned of control characters, and nothing prints the laptop key or an
outside program's own words.

A word that is not ``--file``, ``--root`` or a help flag is never read as an option: ``_normalise`` puts the words after a
``--`` before argparse sees them, so a link or a tag that starts with a dash is an entry (and then refused as not a link).
"""

import argparse
import ctypes
import os
import re
import shutil
import sqlite3
import sys
import threading
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from transcript_shelf import mutex
from transcript_shelf import setup_steps as steps
from transcript_shelf.checker import check_file
from transcript_shelf.line import WAITING, Item, MemoryLine
from transcript_shelf.linestore import DamagedFile, LineStore, NewerFile, open_line
from transcript_shelf.linkline import Command, Entry, Refusal, is_network_path, parse_line
from transcript_shelf.lock import acquire, clear_command_mark, mark_command
from transcript_shelf.proc import contain_self, harden_environment
from transcript_shelf.proc import run as run_program
from transcript_shelf.progress import ProgressBox, Reply, add_reply, failed_reporter, finished_reporter, info_reporter
from transcript_shelf.repo import MARKER, _is_regular_file, note_path, repo_problem
from transcript_shelf.settings import SettingsError, folder_in_force, home_dir, load_settings
from transcript_shelf.startup import Tools, check_tools, tools_from
from transcript_shelf.worker import Context, worker_loop

EXIT_OK, EXIT_FAILED, EXIT_BAD_INPUT, EXIT_CANT_START = 0, 1, 2, 3
MAX_LINES = 10_000  # lines in a list; more is refused before anything is added
MAX_LINE_BYTES = 4096  # a link is at most 2048 characters; a line longer than this is not one, and is dropped as it is read
REFRESH_WAIT_SECONDS = 1.5
TOO_LONG_LINE = "(a line too long to be a link)"  # stands for an oversized line: the parser refuses it like any non-link

LIST_TOO_LONG = f"The list has more than {MAX_LINES:,} lines, so nothing was added."
NETWORK_PATH = ("That path is on a network drive, or on a drive Windows cannot tell is on this laptop. Copy it to this "
                "laptop first.")
EMPTY_ENTRY = "That is empty, not a link."
WORKING_FOLDER = "The working folder could not be used, so nothing was run. Check that its place is a folder you can write to."
LIST_NOT_READ = "The list could not be read, so nothing was added. Give a text file (UTF-8) with one link on each line."
NOTHING_TO_ADD = "Nothing to add: the list has no links."
LINKS_ONLY = "That isn't a link. The command takes links only."
NEEDS_YOU = "Already under Needs you. Run it again with the word again after the link to try again."
LISTED_TWICE = "Listed twice, so this one was skipped."
NOT_WAITING = "Not filed: the link is not waiting in the line."
NOT_TAKEN = "Not filed: it was not taken up."
SETUP_UNFINISHED = "First setup is not finished. Open Transcript Shelf and finish it, then try again."
WINDOW_OPEN = ("Transcript Shelf is open, so it is doing the filing. Close it first, or use tshelf add to put links in its "
               "line.")
CONVERTING = "Transcript Shelf is making your transcripts folder a study library. Try again once that has finished."
NO_CLEANUP = "Transcript Shelf could not set up the clean-up of the programs it starts, so nothing was run."
LINE_DAMAGED = "The saved line could not be read. Open Transcript Shelf, which sets it aside and starts a new one."
LINE_NEWER = "The saved line was made by a newer Transcript Shelf. Install the newer version first."
LINE_BUSY = "The saved line could not be opened just now. Try again in a moment."
NO_ROOT = "No transcripts folder was found here. Run this inside it, or give --root <folder>."
NOT_A_NOTE = "{rel} is not a note path in the transcripts folder (it must be <platform>/<name>.md)."
STOPPED = "Stopped."
UNEXPECTED = "Something unexpected went wrong ({kind})."
NO_CLEANUP_HERE = ("--cleanup is not a command, so nothing was cleaned up. To remove Transcript Shelf and what it keeps, uninstall "
                   "it from Windows Settings, Installed apps.")


class _CantStart(Exception):
    """Why the command cannot start now, in plain words, one line for each argument (exit 3)."""


class _BadInput(Exception):
    """Why an input cannot be used at all, in plain words (exit 2)."""


# ---- the words on the command line -------------------------------------------------------------------------------------------

_OPTIONS = {"add": ("--file",), "run": (), "check": ("--root",)}
_LINK_START = re.compile(r"https?://", re.IGNORECASE | re.ASCII)


def _normalise(argv: list[str]) -> list[str]:
    """``argv`` with every word that is not one of the command's own options (``--file``, ``--root``, a help flag) moved
    after a ``--``, so argparse never reads a link or a tag as an option, whatever it starts with. Only the exact option names
    count (an abbreviation of one is just a word), and an option's value is the word after it."""
    if not argv or argv[0] not in _OPTIONS:
        return argv  # a wrong or missing command: argparse says so
    command, rest = argv[0], argv[1:]
    if rest in (["-h"], ["--help"]):
        return [command, rest[0]]  # help is help only when it is the one word asked; among other words it is an entry
    options: list[str] = []
    words: list[str] = []
    index = 0
    while index < len(rest):
        word = rest[index]
        if word == "--":
            words.extend(rest[index + 1:])
            break
        name, equals, _ = word.partition("=")
        if name in _OPTIONS[command]:
            options.append(word)
            if not equals and index + 1 < len(rest):
                index += 1
                options.append(rest[index])
        else:
            words.append(word)
        index += 1
    return [command, *options, "--", *words]


class _Parser(argparse.ArgumentParser):
    """argparse with its usage error cleaned like every other line: the message echoes the caller's own words, which may hold
    control characters (the fixed usage text is printed as it is)."""

    def error(self, message: str):
        self.print_usage(sys.stderr)
        _complain(f"{self.prog}: error: {message}")
        raise SystemExit(EXIT_BAD_INPUT)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(
        prog="tshelf", allow_abbrev=False,
        description="Put links in Transcript Shelf's line, file them without the window, or check a note.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")
    add = commands.add_parser("add", allow_abbrev=False, help="put links in the line and return at once",
                              description="Put links in the line and return at once, with the window open or closed.")
    add.add_argument("--file", metavar="LIST", help="a text file (UTF-8), one link on each line, each followed by its tags")
    add.add_argument("words", nargs="*", metavar="entry", help="one link, then its tags (for several links, use --file)")
    run = commands.add_parser("run", allow_abbrev=False, help="file links and wait (the window must be closed)",
                              description="File each link in order and wait. It refuses while the window is open.")
    run.add_argument("words", nargs="+", metavar="entry", help="a link, then its tags; more links may follow")
    check = commands.add_parser("check", allow_abbrev=False, help="check a note", description="Check a note's front matter.")
    check.add_argument("--root", metavar="DIR", help="the transcripts folder (default: the one around this folder)")
    check.add_argument("rel", metavar="note", help="the note's path in the folder, like youtube/2026-11-20-a-talk-abc.md")
    return parser


def _entries(words: list[str]) -> list[str]:
    """The entries the words make: each word that starts like a link starts a new one and the words after it are its tags
    (joined with spaces, as the window's own box would hold them). A first word that is not a link is an entry of its own."""
    entries: list[str] = []
    for word in words:
        if not entries or _LINK_START.match(word.strip()):
            entries.append(word)
        else:
            entries[-1] += " " + word
    return entries


_LOCAL_DRIVE_TYPES = frozenset({2, 3, 5, 6})  # GetDriveTypeW: removable, fixed, CD-ROM, RAM disk


def _drive_type(drive: str) -> int:
    """Windows' kind of a drive letter (``X:``), from its own table of drives."""
    return ctypes.WinDLL("kernel32").GetDriveTypeW(drive + "\\")


def _drive_is_remote(drive: str) -> bool:
    """Whether a drive letter may lead to another machine: mapped to a share, or of a kind Windows cannot tell (unknown, no
    such drive, or the question failed). Only a drive Windows names as local is let through."""
    try:
        return _drive_type(drive) not in _LOCAL_DRIVE_TYPES
    except (AttributeError, OSError, ValueError):
        return True


def _on_network(path: str) -> bool:
    """Whether a path the command is given leads to another machine: as typed (``\\\\server\\share``), once made absolute
    against the current folder (a relative path typed inside a share), or on a drive letter mapped to a share. Decided before
    the file system is asked anything about the path itself: making it absolute is text and the current folder only. (A local
    folder that is itself a link to a share is not looked for: someone would have to plant it in the person's own folders.)"""
    if is_network_path(path):
        return True
    full = os.path.abspath(path)
    if is_network_path(full):
        return True
    drive = os.path.splitdrive(full)[0]
    return len(drive) == 2 and drive[1] == ":" and _drive_is_remote(drive)


def _read_list(path: str) -> list[str]:
    """The lines of a UTF-8 list (a byte order mark and Windows line endings are fine), read one line at a time. Refused whole
    when a line cannot be read as text, or the moment line ``MAX_LINES`` + 1 is found (the rest is never read): nothing of it
    is used then. A line longer than ``MAX_LINE_BYTES`` is not a link: it is dropped as it is read (never held) and stands as
    ``TOO_LONG_LINE``, so it is refused on its own and the lines around it are still answered. A path on a network is refused
    before the file system is asked anything."""
    if _on_network(path):
        raise _BadInput(NETWORK_PATH)
    lines: list[str] = []
    try:
        with open(path, "rb") as handle:
            while raw := handle.readline(MAX_LINE_BYTES + 1):
                if len(lines) >= MAX_LINES:
                    raise _BadInput(LIST_TOO_LONG)
                if len(raw) > MAX_LINE_BYTES and not raw.endswith(b"\n"):
                    while (rest := handle.readline(65536)) and not rest.endswith(b"\n"):
                        pass  # the rest of an oversized line is read and let go
                    lines.append(TOO_LONG_LINE)
                    continue
                if not lines and raw.startswith(b"\xef\xbb\xbf"):
                    raw = raw[3:]
                lines.append(raw.decode("utf-8").rstrip("\n"))
    except (OSError, ValueError):  # (UnicodeDecodeError is a ValueError)
        raise _BadInput(LIST_NOT_READ) from None
    return lines


# ---- what is printed ----------------------------------------------------------------------------------------------------------

def _use_utf8() -> None:
    """Standard output and error in UTF-8 whatever the console's code page is, so a title is never lost to an encoding error."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass


def _plain(text: str) -> str:
    """One line of printable text: every control, direction or line-breaking character (a title can hold any of them, and a
    terminal obeys some) becomes a space, and runs of spaces become one."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())


def _say(text: str) -> None:
    print(_plain(text), flush=True)


def _complain(text: str) -> None:
    print(_plain(text), file=sys.stderr, flush=True)


# ---- telling the window ---------------------------------------------------------------------------------------------------------

def _window_name() -> str:
    from transcript_shelf.instance import server_name

    return server_name()


def _tell_window() -> None:
    """Tell an open window that the line has new rows (``refresh`` on its pipe), so it draws them now. No window is the
    normal answer, and nothing that goes wrong here matters: the window reads the line again every moment, and a window that
    opens later reads it at start."""
    try:
        from PySide6.QtCore import QCoreApplication

        from transcript_shelf.instance import ask_first_to_refresh

        application = QCoreApplication.instance() or QCoreApplication([])  # the pipe's calls need one, kept until the ask ends
        if application is not None:
            ask_first_to_refresh(_window_name(), REFRESH_WAIT_SECONDS)
    except Exception:
        pass


# ---- reading an entry ---------------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Answer:
    prefix: str  # "line 4: " for an entry of a list, else ""
    text: str
    entry: Entry | None  # a link the window's parser accepts; None when it was refused (then ``reply`` says why)
    reply: Reply | None


def _judge(prefix: str, text: str) -> _Answer | None:
    """The window's reading of one entry. None for a blank one. A link goes on (``entry``); a refusal has the window's words;
    a word like ``quit`` or ``retry 3`` and a video file path are the window's own, so here they are not links."""
    parsed = parse_line(text)
    if parsed is None:
        return None
    if isinstance(parsed, Refusal):
        return _Answer(prefix, text, None, add_reply(text, MemoryLine(), False, "")[0])  # a refusal never touches the line
    if isinstance(parsed, Command) or parsed.file is not None:
        return _Answer(prefix, text, None, Reply("bad", LINKS_ONLY))
    return _Answer(prefix, text, parsed, None)


def _answers(args: argparse.Namespace) -> list[_Answer]:
    """The window's reading of everything asked. ``add`` takes one link and its tags (all its words are one entry, so a second
    url among them is a tag that looks like a link, and the line is refused) or a list in ``--file``; ``run`` takes any number
    of links, each starting a new entry. A blank list line is skipped; an empty word on the command line is refused."""
    if getattr(args, "file", None):
        pairs = [(f"line {number}: ", line) for number, line in enumerate(_read_list(args.file), start=1)]
        return [answer for answer in (_judge(prefix, text) for prefix, text in pairs) if answer is not None]
    texts = [" ".join(args.words)] if args.command == "add" else _entries(args.words)
    if args.command == "add" and not args.words[0].strip():
        texts = [""]
    return [_judge("", text) or _Answer("", text, None, Reply("bad", EMPTY_ENTRY)) for text in texts]


# ---- add ----------------------------------------------------------------------------------------------------------------------------

class _Counted:
    """The line as ``add_reply`` reads it while a list is added: the waiting rows are read once and kept, because every
    answer would otherwise read the whole line again (a list of thousands would take minutes). The copy is dropped whenever
    another connection has committed since it was read (the window's worker took a row, another command added one), and after
    a reply that is not a plain "added", so a number it says is the number the board shows."""

    def __init__(self, store: LineStore) -> None:
        self._store = store
        self._snapshot = None
        self._version: int | None = None
        self.added = False

    def _still_good(self) -> None:
        if self._snapshot is not None and self._store.data_version() != self._version:
            self._snapshot = None

    def add(self, url: str, topic: str, *, source: str = "paste", file_path: str | None = None,
            file_id: str | None = None, again: bool = False) -> str:
        self._still_good()
        result = self._store.add(url, topic, source=source, file_path=file_path, file_id=file_id, again=again)
        if result == "added" and not again and file_path is None and self._snapshot is not None:
            self._snapshot.waiting.append(Item(0, url, topic, WAITING, "", "", None, None, 0, 0, source=source))
        else:
            self._snapshot = None
        self.added = self.added or result == "added"
        return result

    def snapshot(self):
        self._still_good()
        if self._snapshot is None:
            self._version = self._store.data_version()  # read before the rows: a commit after it makes the copy stale
            self._snapshot = self._store.snapshot()
        return self._snapshot


def _open_line(home: Path, env: Mapping[str, str]) -> LineStore:
    """The saved line as it is, for adding to (the window's recovery and clean-up are its own: nothing is changed here)."""
    path = home / "line.db"
    if not path.is_file():
        raise _CantStart(SETUP_UNFINISHED)  # looking makes no line: the first start does
    try:
        return LineStore(path, folder=folder_in_force(home, env))
    except NewerFile:
        raise _CantStart(LINE_NEWER) from None
    except DamagedFile:
        raise _CantStart(LINE_DAMAGED) from None
    except sqlite3.Error:
        raise _CantStart(LINE_BUSY) from None


def _hold_mutex():
    """The app's named mutex, held while a run works (see the module text); the handle, or None when Windows would not make it."""
    return mutex.create_mutex(mutex.APP_MUTEX)


def _join_the_job() -> None:
    """Contain this process before anything can start a program (a check of the folder asks git): what it starts dies with it."""
    try:
        contain_self()
    except OSError:
        raise _CantStart(NO_CLEANUP) from None


def _blocking(settings, which, git) -> list[str]:
    """What stops links being filed now: the programs that are missing and the transcripts folder's problem (the window's own
    start checks)."""
    report = check_tools(settings, which)
    problem = repo_problem(settings, git)
    return [*report.blocking, *([problem] if problem else [])]


def _settings(home: Path, env: Mapping[str, str]):
    try:
        return load_settings(home, env)
    except SettingsError as error:
        raise _CantStart(str(error)) from None


def _add_command(args: argparse.Namespace, env: Mapping[str, str], which, git) -> int:
    answers = _answers(args)
    if not answers:
        _say(NOTHING_TO_ADD)
        return EXIT_OK
    refused = any(answer.entry is None for answer in answers)
    if all(answer.entry is None for answer in answers):  # nothing to add: nothing else is looked at
        for answer in answers:
            _say(answer.prefix + answer.reply.text)
        return EXIT_BAD_INPUT
    _join_the_job()  # before the conversion check below can ask git
    home = home_dir(env)
    if steps.conversion_running(home, git=git, environ=env):
        raise _CantStart(CONVERTING)
    store = _open_line(home, env)
    try:
        # A line with a mark, or with a filing in its history, is a working install and is not checked again. One with neither
        # is asked what ``run`` asks (the start checks), so ``add`` and ``run`` never disagree about the same install.
        unproven = not store.meta_get(steps.SETUP_DONE_KEY) and store.filed_since(0) == 0
        held = bool(_blocking(_settings(home, env), which, git)) if unproven else True
        if steps.needs_setup(store, held):  # (marks an install that already works, as the window's first open does)
            raise _CantStart(SETUP_UNFINISHED)
        counted = _Counted(store)
        for answer in answers:
            reply = answer.reply
            if answer.entry is not None:
                reply, _ = add_reply(answer.text, counted, False, "", source="command")
            refused = refused or reply.kind == "bad"
            _say(answer.prefix + reply.text)
    finally:
        store.close()
    if counted.added:
        _tell_window()
    return EXIT_BAD_INPUT if refused else EXIT_OK


# ---- run ----------------------------------------------------------------------------------------------------------------------------

class _OnlyOurs:
    """The line as the worker sees it during ``run``: it takes only the links the command was given (the rest of the line
    waits for the window, as it did), in the order they were given; everything else is the real line's."""

    def __init__(self, line) -> None:
        self._line = line
        self._ids: deque[int] = deque()
        self.taken: int | None = None

    def allow(self, id: int) -> None:
        self._ids.append(id)

    def next(self) -> Item | None:
        """The next of our rows that is still waiting. Each is tried once, in order: one that is not waiting (or was taken)
        is not asked for again."""
        while self._ids:
            item = self._line.next(only=self._ids.popleft())
            if item is not None:
                self.taken = item.id
                return item
        return None

    def __getattr__(self, name: str):
        return getattr(self._line, name)


@dataclass
class _Result:
    lines: list[str]
    failed: bool = False
    refused: bool = False


def _run_command(args: argparse.Namespace, env: Mapping[str, str], which, tools: Tools | None, git) -> int:
    answers = _answers(args)
    if not answers or all(answer.entry is None for answer in answers):  # no link to file: nothing is started or locked
        for answer in answers:
            _say(answer.prefix + answer.reply.text)
        if not answers:
            _complain(NOTHING_TO_ADD)
        return EXIT_BAD_INPUT
    _join_the_job()  # first: every program started later is then inside the job and dies with this process
    home = home_dir(env)
    try:
        home.mkdir(parents=True, exist_ok=True)
        lock = acquire(home)
    except OSError:  # a place that is not a folder, or one that cannot be written: a start problem, not a failed link
        raise _CantStart(WORKING_FOLDER) from None
    if lock is None:
        raise _CantStart(WINDOW_OPEN)
    held = _hold_mutex()  # for as long as the run works: Inno's AppMutex then refuses an upgrade or uninstall underneath it
    try:
        try:
            mark_command(home)  # a window opened meanwhile is told a command is filing, not that Transcript Shelf is stuck
        except OSError:
            raise _CantStart(WORKING_FOLDER) from None
        return _run_locked(answers, home, env, which, tools, git)
    finally:
        try:
            clear_command_mark(home)
            lock.release()
        finally:
            mutex.close_mutex(held)  # last: until here the run counts as working


def _run_locked(answers: list[_Answer], home: Path, env: Mapping[str, str], which, tools: Tools | None, git) -> int:
    if steps.conversion_running(home, git=git, environ=env):
        raise _CantStart(CONVERTING)
    settings = _settings(home, env)
    if not (home / "line.db").is_file():
        raise _CantStart(SETUP_UNFINISHED)
    try:
        line, damaged = open_line(home / "line.db", folder=settings.transcripts)
    except NewerFile:
        raise _CantStart(LINE_NEWER) from None
    except sqlite3.Error:
        raise _CantStart(LINE_BUSY) from None
    try:
        if damaged:
            _complain(damaged)
        for message in line.recover():  # a row the last run had claimed goes back once, then fails, as at the window's start
            _complain(message)
        blocking = _blocking(settings, which, git)
        if steps.needs_setup(line, bool(blocking)):  # (an install that already works is marked done, as the window does)
            raise _CantStart(SETUP_UNFINISHED)
        if blocking:
            raise _CantStart(*blocking)
        return _file(answers, settings, line, tools if tools is not None else tools_from(settings, which), git)
    finally:
        line.close()


def _file(answers: list[_Answer], settings, line, tools: Tools, git) -> int:
    """Put each link in the line, then file the links the command was given, in order, with the worker's own ``worker_loop``
    (which updates yt-dlp, files each link, and in a library commits and pushes what it filed). Each link's lines are printed as
    soon as it ends and every line keeps the order the entries were given in."""
    box = ProgressBox()
    results: list[_Result | None] = [None] * len(answers)
    printed = 0
    ours = _OnlyOurs(line)
    ids: dict[int, int] = {}  # the line's id of a link given, and which entry it was
    for index, answer in enumerate(answers):
        if answer.entry is None:
            results[index] = _Result([answer.prefix + answer.reply.text], refused=True)
            continue
        entry = answer.entry
        if line.add(entry.url, entry.topic, source="command", again=entry.again) == "needs you":
            results[index] = _Result([answer.prefix + NEEDS_YOU], failed=True)
            continue
        item = next((i for i in line.snapshot().waiting if i.url == entry.url and i.file_path is None), None)
        if item is None:
            results[index] = _Result([answer.prefix + NOT_WAITING], failed=True)
        elif item.id in ids:
            results[index] = _Result([answer.prefix + LISTED_TWICE])
        else:
            ids[item.id] = index
            ours.allow(item.id)

    def show_ready() -> None:
        nonlocal printed
        while printed < len(results) and results[printed] is not None:
            for text in results[printed].lines:
                _say(text)
            printed += 1

    reporter = finished_reporter(box)

    def finished(outcome) -> None:
        reporter(outcome)
        index = ids[ours.taken]
        # The box holds only this link's own answer (its filing, its refusal or its failure): the worker's other words go to the
        # error stream below, so standard output is one answer for each entry. A refusal by the deleted list is not a filing.
        failed = outcome is None or outcome.kind == "deleted"
        results[index] = _Result([answers[index].prefix + reply.text for reply in box.take_replies()], failed=failed)
        show_ready()

    show_ready()  # the entries that are answered already, up to the first link
    if ids:
        stop = threading.Event()
        ctx = Context(settings, tools, ours, date.today, lambda step, seconds: None, say=_complain, git=git,
                      on_bytes=box.set_bytes, on_progress=box.set_progress, on_info=info_reporter(box),
                      on_failed=failed_reporter(box), on_device=box.set_device)
        # The loop ends the first time it has nothing more of ours to take and has settled the backup: its sleep ends it.
        worker_loop(ctx, finished, sleep=lambda seconds: stop.set(), stop=stop)
    for index, result in enumerate(results):
        if result is None:  # never taken up (the loop ended first): said, not left out
            results[index] = _Result([answers[index].prefix + NOT_TAKEN], failed=True)
    show_ready()
    if any(result.failed for result in results):
        return EXIT_FAILED
    return EXIT_BAD_INPUT if any(result.refused for result in results) else EXIT_OK


# ---- check --------------------------------------------------------------------------------------------------------------------------------

def _find_root(given: str | None) -> Path | None:
    """The transcripts folder: ``--root`` (a relative one is the current folder's), else the nearest folder from the current one
    upward that holds the marker file as a plain file. Either way the marker must be there; no git is asked about."""
    if given is not None:
        if _on_network(given):  # before any call that would reach that machine
            raise _BadInput(NETWORK_PATH)
        folder = Path(os.path.abspath(given))
        return folder if _is_regular_file(folder / MARKER) else None
    here = Path.cwd()
    if _on_network(str(here)):  # the walk up would probe the share for the marker
        raise _BadInput(NETWORK_PATH)
    return next((folder for folder in (here, *here.parents) if _is_regular_file(folder / MARKER)), None)


def _check_command(args: argparse.Namespace) -> int:
    root = _find_root(args.root)
    if root is None:
        raise _CantStart(NO_ROOT)
    rel = args.rel
    if note_path(root, rel) is None:  # the path is refused as text and by where it really leads, before any file is read
        raise _BadInput(NOT_A_NOTE.format(rel=rel))
    problems = check_file(root, rel)
    if not problems:
        _say(f"{rel}: passes the check.")
        return EXIT_OK
    for problem in problems:
        _say(f"{rel}: {problem}")
    return EXIT_FAILED


# ---- the entry point -----------------------------------------------------------------------------------------------------------------

def main(argv: list[str] | None = None, *, env: Mapping[str, str] | None = None, which=shutil.which,
         tools: Tools | None = None, git=run_program) -> int:
    """Run the command and return its exit code (the console script and ``python -m transcript_shelf add|run|check`` both end
    here). ``env`` (default the process's own), ``which``, ``tools`` and ``git`` are replaced in tests."""
    harden_environment()  # first: no program is looked for in the shell's folder, by this process or by anything it starts
    _use_utf8()
    env = os.environ if env is None else env
    words = list(sys.argv[1:] if argv is None else argv)
    if words[:1] == ["--cleanup"]:  # no longer a command (the uninstaller runs TranscriptShelf.exe --cleanup): said, never done
        _complain(NO_CLEANUP_HERE)
        return EXIT_BAD_INPUT
    parser = _parser()
    try:
        args = parser.parse_args(_normalise(words))
        if args.command == "add" and bool(args.file) == bool(args.words):
            parser.error("give a link (with its tags), or --file <list>, not both" if args.file else
                         "give a link (with its tags), or --file <list>")
    except SystemExit as stop:  # the help text (0) or a usage error (2): argparse has said it
        return stop.code if isinstance(stop.code, int) else EXIT_BAD_INPUT
    try:
        if args.command == "add":
            return _add_command(args, env, which, git)
        if args.command == "run":
            return _run_command(args, env, which, tools, git)
        return _check_command(args)
    except _CantStart as refused:
        for reason in refused.args:
            _complain(reason)
        return EXIT_CANT_START
    except _BadInput as refused:
        _complain(str(refused))
        return EXIT_BAD_INPUT
    except KeyboardInterrupt:
        _complain(STOPPED)
        return EXIT_FAILED
    except Exception as error:  # a fault of ours: one plain line, never the error's own words
        _complain(UNEXPECTED.format(kind=type(error).__name__))
        return EXIT_CANT_START if args.command == "add" else EXIT_FAILED
