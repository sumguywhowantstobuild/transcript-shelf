"""Committing the notes the tool filed, in batches, and pushing them to the transcripts backup.

``LineStore``'s outbox holds every note written and not yet committed, with the hash of the bytes written.
``flush_outbox`` commits them in one commit with plain git, taking only those notes (``commit --only``), so
something a session has staged stays staged and uncommitted. It refuses, keeping every row, while the repo is
off ``main`` or in the middle of a merge or rebase. A note that is gone, or was changed since it was filed (a
session is working on it), or is already committed, leaves the outbox without being committed.

``push_backup`` sends ``main`` to ``origin`` only when ``origin``'s push address is exactly the one in
``TRANSCRIPTS_REMOTE`` and that address has been shown to be a private GitHub repository (``backup_privacy``; the
``PrivacyGate`` lets a private answer serve a push only within two minutes of its check, keeps a public answer until
the address changes or the next start, and asks again after an ``unknown`` one). It never prompts and never waits longer than a minute, and a failure is an answer, not
an exception: the worker carries on and the commits stay local. The tool never pulls, fetches or forces.

What a backup address already has is recorded per address, as the exact commit that was pushed to it
(``pushed_ref``): a replacement address starts with nothing recorded, learns what it holds with one read-only
``ls-remote`` once it is shown private, and is never taken for up to date because the old address was. The commit
recorded is the one ``main`` was at when the push began, so a commit made during the push is still counted as not sent.

Every git call is an argument list (no shell) with the notes after ``--``. What git says about a commit that did not go
through never reaches the window: the window gets fixed words, and git's own words go to ``commit-failure.log`` in the
working folder.

In folder mode none of this runs (the worker makes no git call at all).

Only a note (``<platform>/<name>.md``) and the deleted list (``deleted.json`` at the top) are ever committed: any
other row in the outbox is dropped, never committed. ``hand_changes`` looks, without touching anything, for notes a
person deleted, edited, added or renamed by hand, told apart by kind; the tool never stages, commits or restores them by
itself: only the person's click on a notice's button does (``finish_hand_delete``, ``restore_hand_deleted``,
``save_hand_edit`` and ``restore_deleted_list``, each for exactly the paths that notice carries).

One lock (``git_lock``) stands over every git write in a library: the batch commit, the push, the worker taking a video
off the deleted list, and the things the person's own click does here, ``delete_note`` and ``bring_back`` and the four
above. Those act on final paths (the ones ``note_path`` passed, checked again under the lock), commit with ``--only``
those paths (and the deleted list when it changes), and are all or nothing: when a step after the first change fails, the
paths they touched (the notes, and ``deleted.json`` with its earlier bytes) are put back in the folder and the index, and
nothing else is.
"""

import hashlib
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Collection, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from transcript_shelf import net, rules
from transcript_shelf.checker import _escapes, _front_matter, _read, inside
from transcript_shelf.deleted import FILE as DELETED_LIST
from transcript_shelf.deleted import MAX_BYTES as MAX_LIST_BYTES
from transcript_shelf.deleted import ListNotUpdated, ListUnreadable, add_entry, read_deleted, take_off
from transcript_shelf.note import clean_line
from transcript_shelf.notetext import MAX_BYTES as NOTE_MAX_BYTES
from transcript_shelf.proc import Result, run
from transcript_shelf.repo import MARKER, _front_matter_value, find_existing, note_path
from transcript_shelf.settings import GITHUB_NAME, GITHUB_OWNER, Settings

PUSH_SECONDS = 60
LS_REMOTE_SECONDS = 60
PRIVATE_ANSWER_SECONDS = 120  # a "private" answer is used for a push only if its check is at most this old
# The two ways a GitHub repository is written (``.git`` optional), and nothing else: the owner and the name are in
# GitHub's own shapes, so what reaches ``git ls-remote`` is never an option, a helper or another host.
_NAME_LAZY = GITHUB_NAME.replace("}", "}?")  # the name's own ``.git`` ending is matched by the group after it
_GITHUB_REMOTES = (
    re.compile(r"https://github\.com/(" + GITHUB_OWNER + ")/(" + _NAME_LAZY + r")(?:\.git)?", re.ASCII),
    re.compile(r"git@github\.com:(" + GITHUB_OWNER + ")/(" + _NAME_LAZY + r")(?:\.git)?", re.ASCII),
)
_LOCAL_SECONDS = 30  # status, log, rev-parse: local and quick
_COMMIT_SECONDS = 60  # a commit can run the repo's hooks
_IN_PROGRESS = (("MERGE_HEAD", "merge"), ("rebase-merge", "rebase"), ("rebase-apply", "rebase"))
# A transcript note's path in the repo: one platform folder, then the note (``<platform>/<name>.md``).
_NOTE_PATH = re.compile("(" + "|".join(rules.PLATFORMS) + r")/[^/]+\.md", re.ASCII)
CHANGED_WHY = "changed since it was filed; left for the session that edited it"
_NOT_COMMITTABLE = "only notes and the deleted list are committed"
# What the window is told about a commit that did not go through: fixed words (git's own go to the log, below).
COMMIT_REFUSED = "commit: git did not accept the commit, so the notes are kept and tried again after the next batch."
COMMIT_TOO_LONG = "commit: git took too long to commit, so the notes are kept and tried again after the next batch."
GIT_UNREADABLE = "git could not read the transcripts repo. The notes are kept."  # after "commit: ", as the other reasons
GIT_NOT_RUN = "commit: git could not be run. The notes are kept."
_LOG_NAME = "commit-failure.log"
_LOG_CHARS = 4000
_TITLE_SHOWN = 120  # characters of a note's title kept for a notice
# A push that failed for a reason that passes by itself. Anything else (a rejection, a login, a missing
# repository, a message never seen before) needs a person, so the allow-list is of the transient shapes.
_NETWORK_SIGNS = ("could not resolve host", "failed to connect", "couldn't connect", "could not connect",
                  "unable to connect", "connection timed out", "connection refused", "connection reset",
                  "connection was reset", "network is unreachable", "operation timed out", "recv failure",
                  "send failure", "ssl connection timeout", "the remote end hung up unexpectedly",
                  "early eof", "temporary failure in name resolution")


@dataclass(frozen=True)
class FlushResult:
    committed: list[str]
    dropped: list[tuple[str, str]]  # (rel, why) for notes that left the outbox without a commit
    refused: str | None  # why nothing was committed, in plain words; every row is still in the outbox
    unreadable: list[str] = field(default_factory=list)  # notes that could not be read just now; rows kept
    # Set when the repo's state holds the commit back until a person ends it: ("merge" | "rebase", "") or
    # ("branch", <the branch's name, "" when not on one>). The window shows it as the backup's pause.
    paused: tuple[str, str] | None = None


@dataclass(frozen=True)
class PushResult:
    state: str  # "pushed" | "nothing" | "pending" | "needs_you" | "off"
    ahead: int  # local commits that GitHub does not have (after the push, when it worked)
    message: str
    notes: int = 0  # transcript notes those commits add that GitHub does not have (0 after a push that worked)
    # needs_you: "no_origin", "address", "refused", "public" (the repository is public) or "not_github"; pending: "unknown"
    # when the repository could not be shown to be private (nothing was sent), "" when the network did not answer
    reason: str = ""


@dataclass(frozen=True)
class BackupState:
    """What the window shows about the backup (the heading's chip and, when it needs a person, a notice)."""

    state: str  # "unknown" | "off" | "up_to_date" | "after_line" | "pushing" | "pending" | "needs_you" | "paused"
    notes: int = 0  # notes GitHub does not have yet, where known
    # needs_you: "no_origin" | "address" | "refused" | "public" | "not_github"; pending: "unknown" (privacy not shown) |
    # "checking" (the privacy check is still out);
    # paused: "merge" | "rebase" | "branch"
    reason: str = ""
    detail: str = ""  # paused on another branch: its name


_GIT_LOCK = threading.RLock()


def git_lock() -> AbstractContextManager:
    """The one lock every git write in a library runs under (``with git_lock():``): the worker's batch commit and push, the
    worker taking a video off the deleted list, and the commits the person's own clicks make here. One at a time, so a delete
    never races a batch and never rewrites ``deleted.json`` while the worker does. Re-entrant: a call that holds it may call
    another that takes it. A push can hold it for a minute or more, which is why the window waits for a delete on its own
    thread."""
    return _GIT_LOCK


def flush_outbox(store, settings: Settings, git: Callable[..., Result] = run) -> FlushResult:
    """Commit the pending notes in one commit, or say why not. ``store`` is the ``LineStore`` that holds the
    outbox. Under the git lock."""
    with git_lock():
        return _flush_outbox(store, settings, git)


def _flush_outbox(store, settings: Settings, git: Callable[..., Result]) -> FlushResult:
    pending = store.outbox_pending()
    if not pending:
        return FlushResult([], [], None)
    repo = settings.transcripts
    dropped: list[tuple[str, str]] = []
    unreadable: list[str] = []
    try:
        problem, paused = _state_problem(repo, git, settings.home)
        if problem:
            return FlushResult([], dropped, f"commit: {problem}", paused=paused)
        keep: list[str] = []
        for rel, sha256 in pending:
            if not _committable(repo, rel):
                store.outbox_remove(rel)
                dropped.append((rel, _NOT_COMMITTABLE))
                continue
            try:
                why = _leaves_outbox(repo, rel, sha256, git)
            except _Unreadable:
                unreadable.append(rel)  # not this batch; the row stays for the next one
                continue
            if why is None:
                keep.append(rel)
            else:
                store.outbox_remove(rel)
                dropped.append((rel, why))
        if not keep:
            return FlushResult([], dropped, None, unreadable)
        failed = _commit(repo, keep, git, settings.home)
        if failed:
            return FlushResult([], dropped, failed, unreadable)
    except OSError as error:
        _keep_words(settings.home, "git could not be run", str(error))
        return FlushResult([], dropped, GIT_NOT_RUN, unreadable)
    for rel in keep:
        store.outbox_remove(rel)
    return FlushResult(keep, dropped, None, unreadable)


class _Unreadable(Exception):
    """A pending note exists but cannot be read just now (a lock, a permission)."""


def _git(git: Callable[..., Result], repo: Path, args: list[str], timeout: float,
         extra_env: dict[str, str] | None = None) -> Result:
    # No optional locks: a background ``git status`` must never hold the index lock a session's own commit needs.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", **(extra_env or {})}
    return git(["git", "-C", str(repo), *args], env=env, timeout=timeout)


def _keep_words(home: Path | None, what: str, *texts: str) -> None:
    """Git's own words about something that did not go through, kept for whoever looks into it: ``commit-failure.log`` in
    the working folder, replaced each time and cut short. Never shown in the window, and never able to stop the worker.
    With no working folder (a test that gave none) nothing is kept."""
    if home is None:
        return
    body = "\n".join(text.strip() for text in texts if text and text.strip())[:_LOG_CHARS]
    try:
        home.mkdir(parents=True, exist_ok=True)
        (home / _LOG_NAME).write_text(f"{datetime.now().isoformat(timespec='seconds')} {what}\n{body}\n",
                                      encoding="utf-8")
    except OSError:
        pass


def _state_problem(repo: Path, git: Callable[..., Result],
                   home: Path) -> tuple[str | None, tuple[str, str] | None]:
    """Why the repo cannot take a commit right now (None when it can), and, when a person's merge, rebase or other
    branch is the reason, what that is."""
    top = _git(git, repo, ["rev-parse", "--absolute-git-dir"], _LOCAL_SECONDS)
    if top.code != 0 or not top.out.strip():
        _keep_words(home, "git could not read the repo", top.err, top.out)
        return GIT_UNREADABLE, None
    gitdir = Path(top.out.strip())
    for marker, kind in _IN_PROGRESS:
        if (gitdir / marker).exists():
            return ("a merge or rebase is in progress in the transcripts repo. "
                    "The notes are kept and committed after it ends."), (kind, "")
    branch = _git(git, repo, ["symbolic-ref", "--short", "-q", "HEAD"], _LOCAL_SECONDS)
    name = branch.out.strip()
    if branch.code == 0 and name == "main":
        return None, None
    on = name if branch.code == 0 else ""
    where = f"on branch '{name}'" if on else "not on a branch"
    return (f"the transcripts repo is {where}, not 'main'. The notes are kept and committed once it is back on "
            "'main'."), ("branch", on)


def _leaves_outbox(repo: Path, rel: str, sha256: str, git: Callable[..., Result]) -> str | None:
    """Why this note is not committed by the tool, or None when it should be."""
    path = _file_of(repo, rel)
    if path is None:
        return _NOT_COMMITTABLE
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return "the file is gone"
    except OSError:
        raise _Unreadable(rel) from None
    if hashlib.sha256(data).hexdigest() != sha256:
        return CHANGED_WHY
    status = _git(git, repo, ["status", "--porcelain", "--", rel], _LOCAL_SECONDS)
    if status.code == 0 and not status.out.strip():
        history = _git(git, repo, ["log", "-1", "--format=%H", "--", rel], _LOCAL_SECONDS)
        if history.code == 0 and history.out.strip():
            return "already committed"
    return None


def _commit(repo: Path, rels: list[str], git: Callable[..., Result], home: Path) -> str | None:
    """Add and commit exactly these notes. None when it worked, else the window's fixed words for why not (git's own
    words, which may hold a hook's text or a path, go to the log only)."""
    added = _git(git, repo, ["add", "--", *rels], _COMMIT_SECONDS)
    if added.timed_out or added.code != 0:
        return _failed(home, "add", added)
    notes = sum(1 for rel in rels if rel != DELETED_LIST)
    message = (f"transcripts: file {notes} note{'' if notes == 1 else 's'}" if notes
               else "transcripts: update the deleted list")
    committed = _git(git, repo, ["commit", "--only", "-m", message, "--", *rels], _COMMIT_SECONDS)
    if committed.timed_out or committed.code != 0:
        return _failed(home, "commit", committed)
    return None


def _failed(home: Path, step: str, result: Result) -> str:
    if result.timed_out:
        _keep_words(home, f"git {step} took too long")
        return COMMIT_TOO_LONG
    _keep_words(home, f"git {step} exit code {result.code}", result.err, result.out)
    return COMMIT_REFUSED


def _first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def parse_github_remote(remote: object) -> tuple[str, str] | None:
    """``(owner, name)`` of ``https://github.com/<owner>/<name>(.git)`` or ``git@github.com:<owner>/<name>(.git)``;
    None for anything else (another host, a folder, extra parts, an option, a stray space)."""
    if not isinstance(remote, str):
        return None
    for shape in _GITHUB_REMOTES:
        found = shape.fullmatch(remote)
        if found and not set(found.group(2)) <= {"."}:
            return found.group(1), found.group(2)
    return None


def backup_privacy(remote: str, github: Callable[..., net.Response] = net.github,
                   git: Callable[..., Result] = run, cwd: Path | None = None) -> str:
    """Whether ``remote`` is a private GitHub repository: "private", "public", "not_github" or "unknown".

    A public repository answers GitHub's own API with ``private: false``, with no key. A 404 alone could be a private or
    a missing repository, so it is "unknown" until there is positive evidence taken without pushing: ``git ls-remote``
    through the person's own git login (read-only, never prompting, one minute at most) succeeds, which shows the
    repository exists and this person can read it while anyone without a login cannot. ``cwd`` is the transcripts repo:
    the probe then runs with the same git configuration (url rewrites, credential helpers) as the push will. Anything
    else (the network, a busy GitHub, a rate limit, an answer of another shape) is "unknown". Only "private" lets the
    tool push. (A repository GitHub calls "internal" is not told apart from a private one here: that needs a second
    credential and an enterprise organisation, and is parked.)"""
    parsed = parse_github_remote(remote)
    if parsed is None:
        return "not_github"
    owner, name = parsed
    try:
        answer = github("GET", f"/repos/{owner}/{name}", None)
    except (net.NetError, OSError):
        return "unknown"
    if answer.status == 200:
        body = answer.json
        return "public" if isinstance(body, dict) and body.get("private") is False else "unknown"
    if answer.status != 404:
        return "unknown"
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        listed = git(["git", "ls-remote", "--", remote], env=env, cwd=cwd, timeout=LS_REMOTE_SECONDS)
    except OSError:
        return "unknown"
    return "private" if listed.code == 0 and not listed.timed_out else "unknown"


class PrivacyGate:
    """Keeps ``backup_privacy``'s answer for the address it was asked about. A "private" answer allows one push, and only
    within ``PRIVATE_ANSWER_SECONDS`` of the check that gave it: once a push has been attempted on it (``spend``), or it is
    older than that (an idle ask kept it, and no push came), the next push asks GitHub again, so a backup made public while
    the tool runs gets nothing more (the keyless check costs one request to GitHub for each push; GitHub allows about 60 an
    hour, and a limited answer is "unknown", which only delays the backup). ``clock`` is the time source (seconds). A
    "public" or "not_github" answer stands until the address changes (or the tool starts again: the gate lives as long as the worker), and an "unknown" one is asked again each time, so a
    start while offline only delays the backup.

    With ``submit`` (the background thread's), the check runs there and the thread that asks (the worker) never waits for
    it: asking starts the check and answers None ("not yet"); asking again answers once the check is in. ``ready()`` says
    that a check has finished and has not been read yet, so the worker can ask again at its next idle moment and send
    what is waiting. ``cwd`` is the transcripts repo (the probe runs with its git configuration)."""

    def __init__(self, github: Callable[..., net.Response] = net.github, git: Callable[..., Result] = run,
                 submit: Callable[[Callable[[], object]], object] | None = None, cwd: Path | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._at = 0.0  # when the kept answer's check was made
        self._github = github
        self._git = git
        self._submit = submit
        self._cwd = cwd
        self._remote: str | None = None
        self._answer: str | None = None
        self._pending: tuple[str, object] | None = None  # the address being checked, and the ticket of its check

    def forget(self) -> None:
        """The backup address changed (cleared, set or switched): the kept answer and the check still out belong to an
        earlier state of things and are dropped, so the next ask starts a check for the address as it is now."""
        self._remote = self._answer = None
        self._pending = None

    def __call__(self, remote: str) -> str | None:
        if self._answer == "private" and self._too_old(self._at):  # an answer for a push that never came: not good any more
            self._remote = self._answer = None
        if self._answer is not None and remote == self._remote:
            return self._answer
        if remote != self._remote:  # asking about another address ends the first one's answer: no coming back to it
            self._remote = self._answer = None
        if self._submit is None:
            answer = backup_privacy(remote, self._github, self._git, self._cwd)
            return self._keep(remote, answer, self._clock())
        if self._pending is not None and self._pending[0] == remote:
            ticket = self._pending[1]
            if not ticket.done:
                return None
            self._pending = None
            if ticket.error is not None:
                raise ticket.error
            answer, at = ticket.result
            if not (answer == "private" and self._too_old(at)):  # a check the worker read long after it ran is asked again
                return self._keep(remote, answer, at)
        # nothing is being checked for this address (or an older address was): start its check, and say "not yet"
        github, git, cwd, clock = self._github, self._git, self._cwd, self._clock
        self._pending = (remote, self._submit(lambda: (backup_privacy(remote, github, git, cwd), clock())))
        return None

    def spend(self, remote: str) -> None:
        """A push to ``remote`` is being attempted on the strength of a "private" answer: that answer allowed this one push,
        so it is dropped, and the next ask for the address starts a new check (a repository made public while the tool runs
        is then found at the very next push, not at the next start). Only a push that is attempted calls this, so asks that
        send nothing keep the answer and cost no check. A "public" or "not_github" answer is not spent: it stands."""
        if self._answer == "private" and remote == self._remote:
            self._remote = self._answer = None

    def finished(self) -> object | None:
        """The ticket of a check that has finished and whose answer has not been taken yet, or None. The worker remembers
        which ticket it has already acted on, so one finished check that a push cannot use (``origin`` is not the address
        any more) makes one more try, not one every idle moment."""
        pending = self._pending
        return pending[1] if pending is not None and pending[1].done else None

    def ready(self) -> bool:
        """A check has finished and its answer has not been taken yet."""
        return self.finished() is not None

    def _too_old(self, at: float) -> bool:
        return self._clock() - at > PRIVATE_ANSWER_SECONDS

    def _keep(self, remote: str, answer: str, at: float) -> str:
        self._remote, self._answer = (remote, answer) if answer != "unknown" else (None, None)
        self._at = at  # when the check was made: only a "private" answer is ever held against it
        return answer


def push_backup(settings: Settings, git: Callable[..., Result] = run,
                on_sending: Callable[[int], None] | None = None,
                privacy: Callable[[str], str] | None = None,
                still_wanted: Callable[[], bool] | None = None) -> PushResult:
    """Send ``main`` to the backup when there is something to send, ``origin``'s push address is exactly the one in
    ``TRANSCRIPTS_REMOTE`` and that address is a private GitHub repository. ``privacy`` answers for an address (the
    worker's ``PrivacyGate``, which may say None for "not yet"); without one the check is made afresh each call. The push
    goes to the verified address itself and names the commit it captured (``git push -- <address> <commit>:refs/heads/main``),
    after ``origin``'s address has been read again and found unchanged since the check, so what the check approved is what
    receives the notes, and that same commit is what is recorded on success. ``still_wanted`` is asked right before the push:
    False (the live backup address was cleared or changed meanwhile) abandons the attempt. A history that could not be counted
    is "pending" with reason "count", never "nothing". ``on_sending`` hears how many notes are going out, just before the
    push starts. The whole of it runs under the git lock."""
    with git_lock():
        return _push_backup(settings, git, on_sending, privacy, still_wanted)


def _push_backup(settings: Settings, git: Callable[..., Result], on_sending: Callable[[int], None] | None,
                 privacy: Callable[[str], str] | None, still_wanted: Callable[[], bool] | None) -> PushResult:
    expected = settings.transcripts_remote
    if not expected:
        return PushResult("off", 0, "")
    repo = settings.transcripts
    check = privacy if privacy is not None else (lambda remote: backup_privacy(remote, git=git, cwd=repo))
    ahead = notes = 0
    try:
        counted = _ahead(repo, git, expected)
        if counted is None:
            return _not_counted()
        ahead = counted
        notes = _notes_ahead(repo, git, expected) if ahead else 0
        problem = _address_problem(repo, git, expected, ahead, notes)
        if problem is not None:
            return problem
        # Only a repository shown to be private is pushed to: this is asked before any push, whatever the address
        # was last time, and a public or not-GitHub answer is a notice even when there is nothing to send yet.
        answer = check(expected)
        if answer == "public":
            return PushResult("needs_you", ahead, "backup needs you: the backup repository is public, so nothing was "
                              "sent. Notes keep saving here.", notes, "public")
        if answer == "not_github":
            return PushResult("needs_you", ahead, "backup needs you: the backup address is not a GitHub repository, "
                              "so nothing was sent. Notes keep saving here.", notes, "not_github")
        if answer is None:  # the check is still out: the worker goes on, and sends once the answer is in
            if ahead == 0:
                return PushResult("nothing", 0, "")
            return PushResult("pending", ahead, "backup: checking that the backup repository is private; nothing is "
                              "sent until it has been shown to be.", notes, "checking")
        if answer != "private":
            if ahead == 0:
                return PushResult("nothing", 0, "")
            return PushResult("pending", ahead, "backup: could not confirm that the backup repository is private, so "
                              "nothing was sent yet. It will try again after the next batch and at the next start.",
                              notes, "unknown")
        if ahead and not _recorded(repo, git, expected):
            # Nothing is recorded for this address (a replacement, or the first start since the record was made): what it
            # holds is read now that it is shown private, so it is neither taken for empty nor for up to date by a record of
            # another address.
            _establish(repo, git, expected)
            counted = _ahead(repo, git, expected)
            if counted is None:
                return _not_counted()
            ahead = counted
            notes = _notes_ahead(repo, git, expected) if ahead else 0
        if ahead == 0:
            return PushResult("nothing", 0, "")
        # The check, and the lookup above, can have taken a while: the address is read again right before the push, and the
        # push goes to the address that was verified, not to whatever ``origin`` has become.
        changed = _address_problem(repo, git, expected, ahead, notes)
        if changed is not None:
            return changed
        # The commit ``main`` is at now is the one sent and the one recorded: the push names that commit, so a branch that
        # moves from here on changes neither what is sent nor what is recorded.
        starting = _git(git, repo, ["rev-parse", "--verify", "--quiet", "refs/heads/main"], _LOCAL_SECONDS)
        sent_commit = starting.out.strip()
        if starting.code != 0 or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sent_commit):
            return _not_counted()
        # The last look at whether this attempt is still wanted: Save may have cleared or changed the address meanwhile.
        if still_wanted is not None and not still_wanted():
            return PushResult("pending", ahead, "backup: the backup address changed; it is checked again before anything "
                              "is sent.", notes, "checking")
        if on_sending is not None:
            on_sending(notes)
        # The "private" answer allowed this one push: the gate (the worker's) drops it now, so the next push asks again.
        spend = getattr(privacy, "spend", None)
        if spend is not None:
            spend(expected)
        sent = _git(git, repo, ["push", "--", expected, f"{sent_commit}:refs/heads/main"], PUSH_SECONDS,
                    {"GCM_INTERACTIVE": "never"})
    except OSError as error:
        reason = _first_line(str(error)) or type(error).__name__
        return PushResult("pending", ahead, _pending(f"git could not be run: {reason}"), notes)
    if sent.timed_out:
        return PushResult("pending", ahead, _pending("it took too long"), notes)
    if sent.code == 0:
        # Only on success, and only the commit that was sent.
        _git(git, repo, ["update-ref", pushed_ref(expected), sent_commit], _LOCAL_SECONDS)
        # What a push to ``origin`` by name would have recorded (the address check above made it the same place).
        _git(git, repo, ["update-ref", "refs/remotes/origin/main", sent_commit], _LOCAL_SECONDS)
        left = _ahead(repo, git, expected)
        if left is None:  # it went; what is left was not established
            return _not_counted()
        return PushResult("pushed", left, "")
    if any(sign in sent.err.lower() for sign in _NETWORK_SIGNS):
        return PushResult("pending", ahead, _pending("the network did not answer"), notes)
    return PushResult("needs_you", ahead, "backup needs you: GitHub did not accept the push. Follow the fix-up "
                      "steps in how-to.md in the transcripts repo.", notes, "refused")


def _not_counted() -> PushResult:
    """What the repo holds that the backup lacks could not be read: pending, and never "nothing" or "up to date"."""
    return PushResult("pending", 0, "backup: could not read the transcripts repo's history just now, so the backup's state "
                      "is not known. It will try again after the next batch and at the next start.", 0, "count")


def _address_problem(repo: Path, git: Callable[..., Result], expected: str, ahead: int, notes: int) -> PushResult | None:
    """None when every push address of ``origin`` is exactly ``expected`` (``--all``: a push by name goes to every one),
    else the needs-you answer saying why."""
    address = _git(git, repo, ["remote", "get-url", "--push", "--all", "origin"], _LOCAL_SECONDS)
    if address.code != 0:
        return PushResult("needs_you", ahead, "backup needs you: the transcripts repo has no 'origin' to send "
                          "to, so nothing was sent. Notes keep saving here.", notes, "no_origin")
    addresses = address.out.splitlines()
    if not addresses or any(line != expected for line in addresses):
        return PushResult("needs_you", ahead, "backup needs you: the transcripts repo's push address is not "
                          "the one in TRANSCRIPTS_REMOTE, so nothing was sent. Notes keep saving here.", notes,
                          "address")
    return None


def _bound(repo: Path) -> dict[str, str]:
    """The calls that change or read ``origin`` are for this folder's own repository and no other: git is told not to climb
    above the folder (``GIT_CEILING_DIRECTORIES`` is the folder's parent), so a library whose ``.git`` has gone is not
    answered, or given an ``origin``, by a repository further up."""
    return {"GIT_CEILING_DIRECTORIES": str(repo.parent)}


def origin_state(repo: Path, address: str, git: Callable[..., Result] = run) -> str:
    """``"none"`` (no ``origin``, or none that can be read), ``"present"`` (every push address of ``origin`` is exactly
    ``address``) or ``"different"`` (any other). Never looks above ``repo``. A git that cannot be started raises ``OSError``."""
    listed = _git(git, repo, ["remote", "get-url", "--push", "--all", "origin"], _LOCAL_SECONDS, _bound(repo))
    if listed.code != 0:
        return "none"
    if not listed.out.strip() or any(line != address for line in listed.out.splitlines()):
        return "different"
    return "present"


def marker_committed(repo: Path, git: Callable[..., Result] = run) -> bool:
    """Whether the transcripts marker file is in the last commit (``HEAD``) of ``repo``: a library the tool made has it
    committed, a repository with a copied or new marker file does not. Never looks above ``repo``."""
    return _git(git, repo, ["cat-file", "-e", f"HEAD:{MARKER}"], _LOCAL_SECONDS, _bound(repo)).code == 0


def connect_origin(repo: Path, address: str, git: Callable[..., Result] = run) -> str:
    """Make ``origin`` the backup address, by the one rule first setup's backup step and Settings share: a repo with no
    ``origin`` gets ``git remote add origin <address>`` (``"added"``); an ``origin`` whose push addresses all equal the address
    is left (``"present"``); any other ``origin`` is never changed (``"different"``); a ``remote add`` git refused is
    ``"failed"``. The caller has shown the address private and the folder to be the transcripts repo before this is asked;
    git is bound to that folder (``_bound``). A git that cannot be started raises ``OSError``."""
    state = origin_state(repo, address, git)
    if state != "none":
        return state
    added = _git(git, repo, ["remote", "add", "origin", address], _LOCAL_SECONDS, _bound(repo))
    return "added" if added.code == 0 and not added.timed_out else "failed"


def withdraw_origin(repo: Path, address: str, git: Callable[..., Result] = run) -> None:
    """Take back an ``origin`` that ``connect_origin`` has just added for ``address``: removed only while every push address of
    it is still exactly ``address`` (an ``origin`` that is anybody else's is never touched)."""
    if origin_state(repo, address, git) == "present":
        _git(git, repo, ["remote", "remove", "origin"], _LOCAL_SECONDS, _bound(repo))


def _pending(reason: str) -> str:
    return (f"backup: the push did not go through ({reason}). "
            "It will try again after the next batch and at the next start.")


def pushed_ref(address: str) -> str:
    """The private ref that records the commit last pushed to this backup address (one per address: a replacement
    address has none until something is pushed to it or what it holds is read)."""
    # A fixed format label, not the product's name: every library already backed up holds its record under this prefix.
    return "refs/study-transcriber/pushed/" + hashlib.sha256(address.encode("utf-8")).hexdigest()[:24]


def _recorded(repo: Path, git: Callable[..., Result], address: str) -> bool:
    return _git(git, repo, ["rev-parse", "--verify", "--quiet", pushed_ref(address)], _LOCAL_SECONDS).code == 0


def _establish(repo: Path, git: Callable[..., Result], address: str) -> None:
    """Record what the address (already shown private) holds, when that is a commit this repo has and ``main`` contains: one
    read-only ``ls-remote`` of its ``main``. An empty one, a read that fails and a ``main`` that is not an ancestor of
    this one leave nothing recorded, so every commit counts and the push sorts it out (it is refused, never forced, when the
    histories differ)."""
    listed = _git(git, repo, ["ls-remote", "--", address, "refs/heads/main"], LS_REMOTE_SECONDS,
                  {"GCM_INTERACTIVE": "never"})
    if listed.timed_out or listed.code != 0:
        return
    words = listed.out.split()
    if not words or re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", words[0]) is None:
        return
    inside_main = _git(git, repo, ["merge-base", "--is-ancestor", words[0], "refs/heads/main"], _LOCAL_SECONDS)
    if inside_main.code == 0:
        _git(git, repo, ["update-ref", pushed_ref(address), words[0]], _LOCAL_SECONDS)


def _ahead(repo: Path, git: Callable[..., Result], address: str) -> int | None:
    """How many commits on local ``main`` this backup address does not have. With nothing recorded for the address every
    commit counts. A repo with no ``main`` yet, which git says plainly (``rev-parse --verify --quiet`` exits 1), has none:
    that is a verified empty history. A count that failed, timed out or came back unreadable is None: the backup's state was
    not established, and it is never taken for "nothing to send"."""
    main = _git(git, repo, ["rev-parse", "--verify", "--quiet", "refs/heads/main"], _LOCAL_SECONDS)
    if main.timed_out or main.code not in (0, 1):
        return None
    if main.code == 1:
        return 0
    counted = _git(git, repo, ["rev-list", "--count", _span(repo, git, address), "--"], _LOCAL_SECONDS)
    if counted.timed_out or counted.code != 0:
        return None
    try:
        return int(counted.out.strip())
    except ValueError:
        return None


def _span(repo: Path, git: Callable[..., Result], address: str) -> str:
    """The commits the address does not have: after the commit recorded for it, or every commit before the first push."""
    return f"{pushed_ref(address)}..main" if _recorded(repo, git, address) else "main"


def _notes_ahead(repo: Path, git: Callable[..., Result], address: str) -> int:
    """How many transcript notes the commits GitHub does not have add (files outside the platform folders, such as
    the README, are not notes). 0 when git cannot say: the count is only words for the window."""
    listed = _git(git, repo, ["log", "--format=", "--name-only", "--diff-filter=A", "--no-renames",
                              _span(repo, git, address), "--"], _LOCAL_SECONDS)
    if listed.code != 0:
        return 0
    return len({path for path in listed.out.splitlines() if _NOTE_PATH.fullmatch(path.strip())})


def is_note_path(rel: str) -> bool:
    """Whether ``rel`` has the shape of a transcript note's path: one platform folder, then the note."""
    return _NOTE_PATH.fullmatch(rel) is not None


def _file_of(repo: Path, rel: str) -> Path | None:
    """The file an outbox row names: a note, only through ``note_path`` (its shape, no link or junction, a real place inside
    the repo), or the deleted list at the top (inside the repo, links and junctions followed). None for anything else."""
    if rel == DELETED_LIST:
        return repo / rel if inside(repo, rel) is not None else None
    return note_path(repo, rel)


def _committable(repo: Path, rel: str) -> bool:
    """A row the tool may commit. Anything else leaves the outbox without being committed."""
    return _file_of(repo, rel) is not None


@dataclass(frozen=True)
class HandChanges:
    """Notes a person changed in the working folder and nothing has committed yet, told apart by kind (design D6). Each
    list is sorted by path.

    - ``deleted``: ``(path, title)`` of a note gone from the folder (the title from the copy the history last saved).
    - ``edited``: ``(path, title)`` of a note the history has that was changed, or one the app filed and was then changed
      (or whose commit was left for the session that edited it).
    - ``added``: ``(path, file name)`` of a new note the app did not file and that is not a renamed one.
    - ``renamed``: ``(old path, new path, title)`` of a note deleted from one name and new under another that says the same
      platform and video id (found by what the notes say, never by their names).

    ``problem`` is set when git could not say (then nothing else is meaningful, and the window shows nothing new)."""

    deleted: tuple[tuple[str, str], ...] = ()
    edited: tuple[tuple[str, str], ...] = ()
    added: tuple[tuple[str, str], ...] = ()
    renamed: tuple[tuple[str, str, str], ...] = ()
    problem: str | None = None
    # ``(path, SHA-256)`` of each edited, added and renamed-to note as the scan read it. A notice carries them with its paths and
    # the click refuses a note that holds other bytes by then (a note that changes after the notice waits for the next one). Not
    # part of what two looks "find": the same notes with other bytes are the same changes.
    hashes: tuple[tuple[str, str], ...] = field(default=(), compare=False)


_TITLES_READ = 50  # deleted notes whose title is read from the history (for a notice that names five) when no note is new
_RENAME_READS = 100  # with notes deleted and new at once: how many of each are read to find a rename; more is "too many to say"
_TOO_MANY = "too many notes changed at once to tell a rename from a delete"


def hand_changes(repo: Path, git: Callable[..., Result] = run, pending: Sequence[tuple[str, str]] = (),
                 filed: Collection[str] = ()) -> HandChanges:
    """Look (one ``git status``, and with notes deleted, reads of the history) for notes under a platform folder that are
    deleted in the working tree, or changed or new there and not what the outbox says the tool filed (``pending``: its
    ``(rel, sha256)`` rows). ``filed`` are the paths of the notes the app filed (the line's filed rows): such a note is
    "edited", never "added by hand", even when its outbox row is gone. A deletion or a change a session has staged is the
    session's own work and is not reported. The tool never stages, commits or restores anything it finds here."""
    try:
        status = _git(git, repo, ["status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", "--",
                                  *rules.PLATFORMS], _LOCAL_SECONDS)
    except OSError as error:
        return HandChanges(problem=f"git could not be run ({type(error).__name__})")
    if status.timed_out or status.code != 0:
        return HandChanges(problem="git status did not answer")
    recorded = dict(pending)
    known = set(filed) | set(recorded)
    gone: list[str] = []
    new: list[str] = []
    edited: list[tuple[str, str]] = []
    digests: dict[str, str] = {}
    for entry in status.out.split("\0"):
        marks, rel = entry[:2], entry[3:]
        if len(entry) < 4 or not is_note_path(rel):
            continue
        path = note_path(repo, rel)  # a path git lists is still a stored path: it reaches a file only through here
        if path is None:
            continue
        if marks[1] == "D":
            gone.append(rel)
        elif marks[1] == "M" or marks == "??":
            if _too_big(path):
                continue  # never offered: a note this big cannot be saved, and would keep the others from being saved with it
            digest = _sha_of(path)
            if rel in recorded and digest == recorded[rel]:
                continue  # exactly what the tool filed and has not committed yet
            if digest is not None:
                digests[rel] = digest
            if marks[1] == "M" or rel in known:
                edited.append((rel, _title_of(path, rel)))
            else:
                new.append(rel)
    try:
        deleted, renamed, added = _sort_out(repo, git, sorted(gone), sorted(new))
    except OSError as error:
        return HandChanges(problem=f"git could not be run ({type(error).__name__})")
    except _GitFailed as error:
        return HandChanges(problem=str(error))
    shown = {rel for rel, _ in edited} | {rel for rel, _ in added} | {new_rel for _, new_rel, _ in renamed}
    return HandChanges(tuple(deleted), tuple(sorted(edited)), tuple(added), tuple(renamed), None,
                       tuple(sorted((rel, digest) for rel, digest in digests.items() if rel in shown)))


def _too_big(path: Path) -> bool:
    """Whether a file is bigger than a note may be (``NOTE_MAX_BYTES``), or cannot be measured."""
    try:
        return path.stat().st_size > NOTE_MAX_BYTES
    except OSError:
        return True


def _sort_out(repo: Path, git: Callable[..., Result], gone: list[str],
              new: list[str]) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]], list[tuple[str, str]]]:
    """Deleted notes (with their titles), renames and added notes, from the paths gone from the folder and the paths that are
    new in it. A note is a rename of a deleted one when it is new, in the same platform folder, and its front matter holds
    the same platform and video id as the deleted note's last saved copy; the file names are never looked at. Reads the
    history (``cat-file``) and the new files; changes nothing."""
    if not gone:
        return [], [], [(rel, _shown_name(rel)) for rel in new]
    if new and (len(gone) > _RENAME_READS or len(new) > _RENAME_READS):
        raise _GitFailed(_TOO_MANY)  # a rename could hide among them: say nothing rather than call it a delete
    saved: dict[str, tuple[str, tuple[str, str] | None]] = {}  # path -> (title, (platform, video id) or None)
    for rel in gone[:len(gone) if new else _TITLES_READ]:
        data = _blob(repo, git, f"HEAD:{rel}")
        meta = _parsed(data)
        title = clean_line(str(meta.get("title", ""))) if meta else ""
        saved[rel] = (_cut(title) if title else _shown_name(rel), _identity(meta))
    wanted: dict[str, tuple[str, str]] = {}  # new path -> (platform, video id), for the new notes that say one
    for rel in new:
        path = note_path(repo, rel)
        identity = _identity(_parsed(_read_small(path))) if path is not None else None
        if identity is not None:
            wanted[rel] = identity
    deleted: list[tuple[str, str]] = []
    renamed: list[tuple[str, str, str]] = []
    taken: set[str] = set()
    for rel in gone:
        title, identity = saved.get(rel, (_shown_name(rel), None))
        match = None
        if identity is not None:
            match = next((each for each in new if each not in taken and wanted.get(each) == identity
                          and each.partition("/")[0] == rel.partition("/")[0]), None)
        if match is None:
            deleted.append((rel, title))
        else:
            taken.add(match)
            renamed.append((rel, match, title))
    return deleted, renamed, [(rel, _shown_name(rel)) for rel in new if rel not in taken]


def _parsed(data: bytes | None) -> dict | None:
    """The front matter of a note's bytes as the checker reads it (its parser, none of its rules); None when there is none or
    it is not text, or too big."""
    if data is None or len(data) > NOTE_MAX_BYTES:
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    block, _problem = _front_matter(text)
    if block is None:
        return None
    meta, _problem = _read(block)
    return meta


def _identity(meta: dict | None) -> tuple[str, str] | None:
    """The platform and video id a note says it is of; None when it does not say (or the id is none a video has)."""
    if not meta:
        return None
    platform, video_id = meta.get("platform"), clean_line(str(meta.get("video_id", "")))
    if not isinstance(platform, str) or platform not in rules.PLATFORMS or video_id in _NO_ID:
        return None
    return platform, video_id


def _read_small(path: Path) -> bytes | None:
    """A file's bytes when it is a regular file no bigger than a note may be; else None. Never reads more than that."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > NOTE_MAX_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None


def _cut(title: str) -> str:
    return title if len(title) <= _TITLE_SHOWN else title[:_TITLE_SHOWN].rstrip() + "…"


def _shown_name(rel: str) -> str:
    """A note's file name as plain text for a notice, cut short."""
    return _cut(clean_line(rel.rpartition("/")[2]))


def _sha_of(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _title_of(path: Path, rel: str) -> str:
    """The note's title from its front matter, cut short; the file's name when it cannot be read. Plain text."""
    title = clean_line(_front_matter_value(path, "title") or "")
    if not title:
        return rel.rsplit("/", 1)[-1]
    return title if len(title) <= _TITLE_SHOWN else title[:_TITLE_SHOWN].rstrip() + "…"


# ---- deleting a note and bringing it back: the person's click on a note, one note at a time ---------------------------------

_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}", re.ASCII)
_NO_ID = ("", "(unknown)")  # a video with no id of its own (``deleted.py`` never matches these)
_FILE_ID = "file-"  # a note made from a dropped video file has the tool's own id: it is never on the deleted list
_LITERAL = {"GIT_LITERAL_PATHSPECS": "1"}  # a name with [ ] or * in it is that name, never a pattern that names other notes
_PUT_BACK_TRIES = 3  # a put back that meets ``index.lock`` tries again this many times, ``_RETRY_SECONDS`` apart
_RETRY_SECONDS = 0.2
_COMMITS_SCANNED = 400  # the newest commits looked through for a deleted note
_DELETIONS_READ = 100  # the newest deletions of notes read to find a video's
_MERGE_WORDS = "the library is in the middle of a merge, or not on its main branch. Finish that first, then try again."
NOT_DELETED_CHANGED = "Not deleted: the note changed while the question was open. Open it again from the board."
NOT_DELETED_SAVE = ("Not deleted: the library's history couldn't be saved, so the note was put back as it was. Try "
                    "again in a moment.")
NOT_DELETED_LIST = "Not deleted: the deleted list (deleted.json) can't be read. Fix that first (see the notice above)."
NOT_DELETED_GIT = "Not deleted: git could not read the library, so nothing was changed. Try again in a moment."
NOT_DELETED_UNREADABLE = "Not deleted: the note could not be read just now. Try again in a moment."
NOT_BROUGHT_BACK_PLACE = "Not brought back: a note is already at that place in your folder."
NOT_BROUGHT_BACK_FILED = "Not brought back: this video is already filed in your folder."
NOT_BROUGHT_BACK_SAVE = ("Not brought back: the library's history couldn't be saved, so nothing was changed. Try again in "
                         "a moment.")
NOT_BROUGHT_BACK_LIST = ("Not brought back: the deleted list (deleted.json) can't be read. Fix that first (see the notice "
                         "above).")
NOT_BROUGHT_BACK_GIT = "Not brought back: git could not read the library, so nothing was changed. Try again in a moment."
# When even putting things back failed (``index.lock`` held), the words must not say it was put back: a deletion may be waiting.
NOT_DELETED_STUCK = ("Not deleted: the library's history could not be put back as it was, and the note's deletion may still "
                     "be waiting in it. Look at the library before you try again.")
NOT_BROUGHT_BACK_STUCK = ("Not brought back: the library's history could not be put back as it was, and the note may be "
                          "waiting in it. Look at the library before you try again.")
NO_SAVED_COPY = "No saved copy of this note was found in the library's history. File it anyway transcribes it again."
_SAVE_MESSAGE_NEW = "transcripts: file 1 note"  # a note not yet in the history is saved the way a batch saves it
_SAVE_MESSAGE_EDIT = "transcripts: save an edit"


def state_words(verb: str) -> str:
    """The answer to a commit asked for while the library is mid-merge or off ``main``: ``verb`` is "Not deleted", "Not
    brought back", "Not saved" or "Not finished"."""
    return f"{verb}: {_MERGE_WORDS}"


@dataclass(frozen=True)
class DeleteResult:
    ok: bool
    message: str  # the reply line's words, plain text


@dataclass(frozen=True)
class DeleteFacts:
    """What the question before a delete says about the note, read now: its title (plain text), its site, where it came
    from (``kind``: "link" is a video of a site, "file" a dropped video file, "unknown" a note with no readable id) and whether
    it was edited by hand since it was saved to the library's history."""

    title: str
    platform: str
    kind: str
    edited: bool


class _Refused(Exception):
    """A step said no before anything was changed; its words are the answer the person gets."""


class _GitFailed(Exception):
    """Git said no, or took too long, to a question that has to be answered."""


@dataclass(frozen=True)
class _Seen:
    path: Path
    data: bytes
    facts: DeleteFacts
    entry: dict[str, str] | None  # the deleted list's entry (platform, video_id, title, deleted_on), or None
    in_head: bool  # the library's history has this note
    needs_save: bool  # not in the history, or not as the folder has it


def delete_note(repo: Path, rel: str, *, git: Callable[..., Result] = run, store=None, home: Path | None = None,
                today: Callable[[], date] = date.today) -> DeleteResult:
    """Delete one note of a study library on the person's say-so, all or nothing, under the git lock.

    ``rel`` goes through ``note_path`` here, under the lock, and what it names must be an absolute path to a regular file
    (never a folder named like a note, never a link). The library must be on ``main`` with no merge in progress, and
    ``deleted.json`` must be readable. A note the history does not have yet (filed moments ago, still in the outbox) or has
    only as an earlier version (edited by hand) is committed first, alone (``--only``), so what comes back is what was
    deleted. Then ``git rm`` of that note and the deleted-list entry go in one ``--only`` commit ``transcripts: delete``. The
    entry's platform is the note's folder; its video id and title are read from the note through the checker (from the
    history's copy when the checker refuses the note as it is now); a dropped file's note (id ``file-...``) and a note whose
    id cannot be read get no entry. When a step after the first change fails, only the paths it touched go back, in the
    folder and the index; another note's staged bytes are not touched. ``store`` (the line's outbox) loses the rows of what
    was committed."""
    with git_lock():
        return _delete_note(repo, rel, git, store, home, today)


def delete_facts(repo: Path, rel: str, *, git: Callable[..., Result] = run,
                 home: Path | None = None) -> DeleteFacts | str:
    """What the question should say, or the plain words of why the note cannot be deleted now (a string). Reads only."""
    try:
        return _inspect(repo, rel, git, home, "Not deleted", date.today).facts
    except _Refused as refused:
        return str(refused)
    except (OSError, _GitFailed) as error:
        _keep_words(home, "git could not be asked", str(error))
        return NOT_DELETED_GIT


def _delete_note(repo, rel, git, store, home, today) -> DeleteResult:
    try:
        seen = _inspect(repo, rel, git, home, "Not deleted", today)
        saved = _save_first(repo, git, home, rel, seen)
        if saved is not None:
            return DeleteResult(False, saved)
    except _Refused as refused:
        return DeleteResult(False, str(refused))
    except (OSError, _GitFailed) as error:
        _keep_words(home, "git could not be asked", str(error))
        return DeleteResult(False, NOT_DELETED_GIT)
    if seen.needs_save:
        _forget(store, [rel])  # the note is in the history now, whatever becomes of the delete
    title = seen.facts.title
    list_path = repo / DELETED_LIST
    rels = [rel, DELETED_LIST] if seen.entry is not None else [rel]
    try:
        undo = _Undo(repo, git, home, rels, [seen.path, list_path] if seen.entry is not None else [seen.path])
        before = _head(repo, git)
    except (OSError, _GitFailed) as error:
        _keep_words(home, "git could not be asked", str(error))
        return DeleteResult(False, NOT_DELETED_GIT)
    try:
        removed = _gitp(git, repo, ["rm", "-q", "--", rel], _COMMIT_SECONDS)
        if not _ok(removed):
            _keep_words(home, f"git rm exit code {removed.code}", removed.err, removed.out)
            raise _Refused(NOT_DELETED_SAVE)
        if seen.entry is not None:
            add_entry(repo, seen.entry)
            added = _gitp(git, repo, ["add", "--", DELETED_LIST], _COMMIT_SECONDS)
            if not _ok(added):
                _keep_words(home, f"git add exit code {added.code}", added.err, added.out)
                raise _Refused(NOT_DELETED_SAVE)
        if not _commit_paths(repo, git, home, "transcripts: delete", rels, before):
            raise _Refused(NOT_DELETED_SAVE)
    except ListUnreadable:
        return DeleteResult(False, NOT_DELETED_LIST if undo.put_back() else NOT_DELETED_STUCK)
    except (_Refused, OSError, ValueError) as error:
        _keep_words(home, "a delete was put back", str(error))
        return DeleteResult(False, NOT_DELETED_SAVE if undo.put_back() else NOT_DELETED_STUCK)
    _forget(store, rels)
    return DeleteResult(True, f"Deleted: {title}.")


def _inspect(repo: Path, rel: str, git, home, verb: str, today) -> _Seen:
    """Everything a delete needs to know, before anything is changed: the checked path, the library's state, the deleted
    list, the note as it is and as the history has it. Raises ``_Refused`` with the person's words, or ``_GitFailed`` /
    ``OSError`` when git cannot be asked."""
    path = _deletable(repo, rel)
    if path is None:
        raise _Refused(NOT_DELETED_CHANGED)
    problem, paused = _state_problem(repo, git, home)
    if problem:
        raise _Refused(state_words(verb) if paused is not None else NOT_DELETED_GIT)
    if read_deleted(repo).problem is not None:
        raise _Refused(NOT_DELETED_LIST)
    try:
        data = path.read_bytes()
    except OSError:
        raise _Refused(NOT_DELETED_UNREADABLE) from None
    looked = _git(git, repo, ["cat-file", "-e", f"HEAD:{rel}"], _LOCAL_SECONDS)
    if looked.timed_out:
        raise _GitFailed("cat-file took too long")
    in_head = looked.code == 0
    status = _gitp(git, repo, ["status", "--porcelain", "-z", "--untracked-files=all", "--", rel], _LOCAL_SECONDS)
    if not _ok(status):
        raise _GitFailed("status did not answer")
    needs_save = not in_head or bool(status.out.strip("\0 \n"))
    meta = _fields(rel, data)
    if meta is None and in_head:  # refused as it is now: what the history last saved says what it is
        saved = _blob(repo, git, f"HEAD:{rel}")
        meta = _fields(rel, saved) if saved is not None else None
    name = rel.rpartition("/")[2].removesuffix(".md")
    platform = rel.partition("/")[0]
    if meta is None:
        facts, entry = DeleteFacts(name, platform, "unknown", in_head and needs_save), None
    else:
        title = clean_line(str(meta.get("title", ""))) or name
        video_id = clean_line(str(meta.get("video_id", "")))
        if video_id.startswith(_FILE_ID):
            kind, entry = "file", None
        elif video_id in _NO_ID:
            kind, entry = "unknown", None
        else:
            kind, entry = "link", {"platform": platform, "video_id": video_id, "title": title,
                                   "deleted_on": today().isoformat()}
        facts = DeleteFacts(title, platform, kind, in_head and needs_save)
    return _Seen(path, data, facts, entry, in_head, needs_save)


def _deletable(repo: Path, rel: str) -> Path | None:
    """The one path a delete may act on: what ``note_path`` says, an absolute path to a regular file that is not a link
    (a folder named like a note, a missing file and a link are not)."""
    path = note_path(repo, rel)
    if path is None or not path.is_absolute():
        return None
    try:
        if os.path.islink(path) or os.path.isjunction(path) or not path.is_file():
            return None
    except OSError:
        return None
    return path


def _fields(rel: str, data: bytes) -> dict | None:
    """The note's front matter, read through the checker's own reading (its size limit, its safe loader) and held to its
    rules and to its folder (the note's ``platform`` is the folder ``rel`` is in); None when the checker would refuse the
    note, or it is too big or not text. The checker's file-name rule (``<date>-<name>.md``) is the one rule left out: a
    note is told by its front matter, never by its name, and Obsidian renames to any name the person types (design D6)."""
    if _escapes(rel):
        return None
    meta = _parsed(data)  # None for too big, not text, no front matter, or front matter the checker cannot read
    if meta is None or rules.check(meta) or meta.get("platform") != rel.partition("/")[0]:
        return None
    return meta


def _blob(repo: Path, git, spec: str) -> bytes | None:
    """The bytes of ``<commit>:<path>`` from the history, no more than a note's limit; None when it is not there."""
    size = _git(git, repo, ["cat-file", "-s", spec], _LOCAL_SECONDS)
    if size.timed_out:
        raise _GitFailed("cat-file took too long")
    try:
        if size.code != 0 or int(size.out.strip()) > NOTE_MAX_BYTES:
            return None
    except ValueError:
        return None
    blob = _git(git, repo, ["cat-file", "blob", spec], _LOCAL_SECONDS)
    return blob.out.encode("utf-8") if _ok(blob) else None


def _ok(result: Result) -> bool:
    return not result.timed_out and result.code == 0


def _gitp(git, repo: Path, args: list[str], timeout: float) -> Result:
    """``_git`` for a call that is given a note's path: the path is read literally (``GIT_LITERAL_PATHSPECS``)."""
    return _git(git, repo, args, timeout, _LITERAL)


def _head(repo: Path, git) -> str | None:
    found = _git(git, repo, ["rev-parse", "--verify", "--quiet", "HEAD"], _LOCAL_SECONDS)
    word = found.out.strip()
    return word if _ok(found) and _SHA.fullmatch(word) else None


def _save_first(repo: Path, git, home, rel: str, seen: _Seen) -> str | None:
    """A note the history does not have as the folder has it is committed first, alone, so what is deleted (and comes back)
    is the person's note exactly. None when done or not needed; else the words for why not (the index put back)."""
    if not seen.needs_save:
        return None
    undo = _Undo(repo, git, home, [rel], [])
    before = _head(repo, git)
    added = _gitp(git, repo, ["add", "--", rel], _COMMIT_SECONDS)
    if _ok(added) and _commit_paths(repo, git, home, _SAVE_MESSAGE_EDIT if seen.in_head else _SAVE_MESSAGE_NEW, [rel],
                                    before):
        return None
    if not _ok(added):
        _keep_words(home, f"git add exit code {added.code}", added.err, added.out)
    return NOT_DELETED_SAVE if undo.put_back() else NOT_DELETED_STUCK


def _commit_paths(repo: Path, git, home, message: str, rels: list[str], before: str | None) -> bool:
    """``git commit --only`` of exactly ``rels``. True when the commit is in: also when git said no but ``HEAD`` has moved
    (a commit that finished as it was stopped), since putting things back after that would leave a half-done delete."""
    done = _gitp(git, repo, ["commit", "--only", "-m", message, "--", *rels], _COMMIT_SECONDS)
    if _ok(done):
        return True
    _keep_words(home, "git commit took too long" if done.timed_out else f"git commit exit code {done.code}", done.err, done.out)
    now = _head(repo, git)
    return now is not None and now != before


def _forget(store, rels: list[str]) -> None:
    """What was committed leaves the outbox. Never undoes a commit that is in."""
    if store is None:
        return
    for rel in rels:
        try:
            store.outbox_remove(rel)
        except Exception:
            pass


class _Undo:
    """What a step is about to change, as it is now: each path's index entry (mode and blob, or nothing) and each file's bytes
    (or that it is not there). ``put_back`` returns exactly those and nothing else, so another note staged beforehand keeps
    its staged bytes."""

    def __init__(self, repo: Path, git, home, rels: list[str], files: list[Path]) -> None:
        self._repo, self._git, self._home = repo, git, home
        self._index = _index_entries(repo, git, rels)
        self._files = {path: _bytes_or_none(path) for path in files}

    def put_back(self) -> bool:
        """Put the files and the index entries back. Each index step is tried a few times (another program may hold
        ``index.lock`` for a moment); True only when everything is back. Otherwise git's own words are kept in the log and
        the caller must not say the note was put back as it was."""
        everything = True
        for path, data in self._files.items():
            try:
                _replace_file(path, data)
            except OSError as error:
                _keep_words(self._home, "a file could not be put back", str(error))
                everything = False
        for rel, entry in self._index.items():
            if entry is None:
                args = ["update-index", "--force-remove", "--", rel]
            else:
                args = ["update-index", "--add", "--cacheinfo", f"{entry[0]},{entry[1]},{rel}"]
            if not self._try(args):
                everything = False
        return everything

    def _try(self, args: list[str]) -> bool:
        for attempt in range(_PUT_BACK_TRIES):
            if attempt:
                time.sleep(_RETRY_SECONDS)
            try:
                done = _git(self._git, self._repo, args, _LOCAL_SECONDS)
            except OSError as error:
                _keep_words(self._home, "the index could not be put back", str(error))
                continue
            if _ok(done):
                return True
            _keep_words(self._home, f"git {args[0]} exit code {done.code}", done.err, done.out)
        return False


def _index_entries(repo: Path, git, rels: list[str]) -> dict[str, tuple[str, str] | None]:
    """What the index holds for each path now: ``(mode, blob)``, or None for a path it does not hold."""
    found: dict[str, tuple[str, str] | None] = {rel: None for rel in rels}
    if not rels:  # nothing in the index is touched (``ls-files`` with no path would list all of it)
        return found
    listed = _gitp(git, repo, ["ls-files", "-s", "-z", "--", *rels], _LOCAL_SECONDS)
    if not _ok(listed):
        raise _GitFailed("ls-files did not answer")
    for entry in listed.out.split("\0"):
        if not entry:
            continue
        meta, _, path = entry.partition("\t")
        parts = meta.split()
        if len(parts) != 3 or parts[2] != "0" or path not in found:  # a conflict, or a path that was not asked for
            raise _GitFailed("the index holds something this does not know how to put back")
        found[path] = (parts[0], parts[1])
    return found


def _bytes_or_none(path: Path) -> bytes | None:
    return path.read_bytes() if os.path.lexists(path) else None


def _replace_file(path: Path, data: bytes | None) -> None:
    """Put a file back to ``data`` in one step (a temporary file beside it, then a replace); None means it was not there."""
    if data is None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".restore-", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def bring_back(repo: Path, rel: str, *, git: Callable[..., Result] = run, home: Path | None = None) -> DeleteResult:
    """Bring a deleted note back exactly as it was when it was deleted, with the person's marks, tags and edits (never a new
    transcription): the note of ``rel`` is restored from the commit before its own deletion (``git restore
    --source=<commit>^``), its entry comes off the deleted list, and one ``--only`` commit ``transcripts: restore`` takes the
    note and the list. Under the git lock, all or nothing as ``delete_note``. Refused while something is at that place in the
    folder or the same video is filed there already."""
    with git_lock():
        return _bring_back(repo, rel, git, home)


def _bring_back(repo, rel, git, home) -> DeleteResult:
    try:
        problem, paused = _state_problem(repo, git, home)
        if problem:
            return DeleteResult(False, state_words("Not brought back") if paused is not None else NOT_BROUGHT_BACK_GIT)
        if read_deleted(repo).problem is not None:
            return DeleteResult(False, NOT_BROUGHT_BACK_LIST)
        path = note_path(repo, rel)
        if path is None or os.path.lexists(path) or os.path.lexists(repo / rel):
            return DeleteResult(False, NOT_BROUGHT_BACK_PLACE)
        deletion = _deletion_commit(repo, git, rel)
        if deletion is None:
            return DeleteResult(False, NO_SAVED_COPY)
        data = _blob(repo, git, f"{deletion}^:{rel}")
        meta = _fields(rel, data) if data is not None else None
        platform = rel.partition("/")[0]
        video_id = clean_line(str(meta.get("video_id", ""))) if meta else ""
        counted = meta is not None and video_id not in _NO_ID and not video_id.startswith(_FILE_ID)
        if counted and find_existing(repo, platform, video_id) is not None:
            return DeleteResult(False, NOT_BROUGHT_BACK_FILED)
        title = (clean_line(str(meta.get("title", ""))) if meta else "") or rel.rpartition("/")[2].removesuffix(".md")
        list_path = repo / DELETED_LIST
        undo = _Undo(repo, git, home, [rel, DELETED_LIST], [path, list_path])
        before = _head(repo, git)
        made_folder = not path.parent.exists()
    except (OSError, _GitFailed) as error:
        _keep_words(home, "git could not be asked", str(error))
        return DeleteResult(False, NOT_BROUGHT_BACK_GIT)
    rels = [rel]
    try:
        restored = _gitp(git, repo, ["restore", f"--source={deletion}^", "--", rel], _COMMIT_SECONDS)
        if not _ok(restored):
            _keep_words(home, f"git restore exit code {restored.code}", restored.err, restored.out)
            raise _Refused("restore")
        if _deletable(repo, rel) is None:  # what came back is a regular file at the checked place, or nothing is kept
            raise _Refused("the restored file is not at the checked place")
        added = _gitp(git, repo, ["add", "--", rel], _COMMIT_SECONDS)
        if not _ok(added):
            raise _Refused("add")
        if counted and take_off(repo, platform, video_id) is not None:
            rels.append(DELETED_LIST)
            added = _gitp(git, repo, ["add", "--", DELETED_LIST], _COMMIT_SECONDS)
            if not _ok(added):
                raise _Refused("add the list")
        if not _commit_paths(repo, git, home, "transcripts: restore", rels, before):
            raise _Refused("commit")
    except (_Refused, OSError, ListNotUpdated) as error:
        _keep_words(home, "a bring back was put back", str(error))
        whole = undo.put_back()
        if made_folder:
            try:
                path.parent.rmdir()
            except OSError:
                pass
        return DeleteResult(False, NOT_BROUGHT_BACK_SAVE if whole else NOT_BROUGHT_BACK_STUCK)
    return DeleteResult(True, f"Brought back: {title}.")


def _deletion_commit(repo: Path, git, rel: str) -> str | None:
    """The newest commit that deleted ``rel`` itself (not one that renamed it away), as the how-to finds it:
    ``git log --diff-filter=D -- <rel>``."""
    listed = _gitp(git, repo, ["log", "-M", "--diff-filter=D", "--format=%H", "-n", "20", "--", rel], _LOCAL_SECONDS)
    if not _ok(listed):
        raise _GitFailed("log did not answer")
    for word in listed.out.split():
        if _SHA.fullmatch(word) and _deleted_in(repo, git, word, rel):
            return word
    return None


def _deleted_in(repo: Path, git, commit: str, rel: str) -> bool:
    """Whether ``commit`` really deleted ``rel``: it is a deletion in that commit's own changes, with renames paired, so a note
    that was only renamed (a ``R`` line, not a ``D`` one) is not taken for deleted."""
    changes = _git(git, repo, ["diff-tree", "--no-commit-id", "--name-status", "-r", "-z", "-M", commit], _LOCAL_SECONDS)
    if not _ok(changes):
        raise _GitFailed("diff-tree did not answer")
    parts = changes.out.split("\0")
    index = 0
    while index < len(parts) - 1:
        status = parts[index]
        index += 1
        paths = 2 if status[:1] in ("R", "C") else 1
        if status == "D" and parts[index] == rel:
            return True
        index += paths
    return False


def find_deletion(repo: Path, platform: str, video_id: str, *, git: Callable[..., Result] = run) -> str | None:
    """The path of the newest deleted note of this video, found by what the notes say, not by their names: the newest
    commits that deleted a note under ``<platform>/`` are walked, and the first whose copy before the deletion (read
    through the checker) holds this platform and video id is the one (so a note deleted by 0.2.0's procedure, and a note
    renamed before it was deleted, are found). None when there is none. Reads only."""
    wanted = clean_line(video_id)
    if wanted in _NO_ID:
        return None
    listed = _git(git, repo, ["-c", "core.quotepath=off", "log", "-M", "--diff-filter=D", "--name-status", "--format=commit:%H",
                              "-n", str(_COMMITS_SCANNED)], _LOCAL_SECONDS)
    if not _ok(listed):
        return None
    current = ""
    read = 0
    for line in listed.out.splitlines():
        if line.startswith("commit:"):
            current = line[7:]
            continue
        status, _, path = line.partition("\t")
        if (status != "D" or not _SHA.fullmatch(current) or not path.startswith(platform + "/")
                or _NOTE_PATH.fullmatch(path) is None):
            continue
        read += 1
        if read > _DELETIONS_READ:
            return None
        try:
            data = _blob(repo, git, f"{current}^:{path}")
        except _GitFailed:
            return None
        meta = _fields(path, data) if data is not None else None
        if (meta is not None and meta.get("platform") == platform
                and clean_line(str(meta.get("video_id", ""))) == wanted):
            return path
    return None


# ---- notes changed outside the app: Finish deleting, Bring it back, Save my edit, the deleted list's last saved copy -----------
# Each acts only on the paths the notice that was clicked carries (what its scan showed), checks them again at the click (the
# folder can change while a notice stands), runs under the one git lock, and commits with ``--only`` exactly those paths. The
# tool never does any of it by itself: a click is the only way in.

NOT_BROUGHT_BACK_RESTORE = "Not brought back: git could not restore the notes, so nothing was changed. Try again in a moment."
NOT_BROUGHT_BACK_RESTORE_STUCK = ("Not brought back: git could not restore the notes, and some may be in your folder already. "
                                  "Look at the folder before you try again.")
NOT_BROUGHT_BACK_LINK = ("Not brought back: deleted.json is a link, not a file, so it was left alone. Fix or delete it "
                         "yourself, then try again.")
NOT_BROUGHT_BACK_LIST_BOTH = ("Not brought back: the last saved copy of the deleted list can't be read either, so nothing was "
                              "changed.")
NO_SAVED_LIST = "No saved copy of the deleted list was found in the library's history."
_LIST_RESTORED = "Brought back the last saved copy of the deleted list."
_SUBJECT_EDIT = "transcripts: save an edit"
_SUBJECT_NEW = "transcripts: save a note"
_SUBJECT_RENAME = "transcripts: rename a note"


def _hand_words(verb: str, kind: str) -> str:
    """The reply for a hand-change action that did not go through: ``verb`` is "Not finished", "Not brought back" or "Not
    saved"; ``kind`` says why."""
    return {
        "changed": f"{verb}: the folder changed while the notice was showing. Look at the notices again.",
        "save": f"{verb}: the library's history couldn't be saved, so everything was put back as it was. Try again in a moment.",
        "git": f"{verb}: git could not read the library, so nothing was changed. Try again in a moment.",
        "stuck": (f"{verb}: the library's history could not be put back as it was, and a change may still be waiting in it. "
                  "Look at the library before you try again."),
        "list": f"{verb}: the deleted list (deleted.json) can't be read. Fix that first (see the notice above).",
    }[kind]


def _checked(repo: Path, rels: Sequence[str]) -> bool:
    """Whether ``rels`` are some distinct note paths that each pass ``note_path`` (the shape, no link or junction, inside the
    folder). A path from a notice is a stored path: it reaches a file only through here."""
    if not rels or len(set(rels)) != len(rels):
        return False
    return all(isinstance(rel, str) and is_note_path(rel) and note_path(repo, rel) is not None for rel in rels)


def _not_ready(repo: Path, git: Callable[..., Result], home: Path | None, verb: str, *, list_needed: bool = False) -> str | None:
    """Why a commit cannot be made now, in the person's words (None when it can): the library is off ``main`` or in a merge,
    git cannot be asked, or (when the deleted list is going to change) the list cannot be read."""
    problem, paused = _state_problem(repo, git, home)
    if problem:
        return state_words(verb) if paused is not None else _hand_words(verb, "git")
    if list_needed and read_deleted(repo).problem is not None:
        return _hand_words(verb, "list")
    return None


def _entry_of(rel: str, meta: dict | None, today: Callable[[], date]) -> dict[str, str] | None:
    """The deleted-list entry for a note whose last saved copy said ``meta`` (read through the checker): its platform is the
    note's folder. None for a note the checker refuses, one with no id, and one made from a dropped file (``file-...``)."""
    if meta is None:
        return None
    video_id = clean_line(str(meta.get("video_id", "")))
    if video_id in _NO_ID or video_id.startswith(_FILE_ID):
        return None
    title = clean_line(str(meta.get("title", ""))) or rel.rpartition("/")[2].removesuffix(".md")
    return {"platform": rel.partition("/")[0], "video_id": video_id, "title": title, "deleted_on": today().isoformat()}


def _scan_at_the_click(repo: Path, git: Callable[..., Result], store, filed: Collection[str]) -> HandChanges:
    """The look at the folder a click makes: with the outbox rows and the filed paths the notice's own scan was given, so the
    click sees the same changes the notice showed."""
    pending = store.outbox_pending() if store is not None else ()
    return hand_changes(repo, git, pending, filed)


def finish_hand_delete(repo: Path, rels: tuple[str, ...], *, git: Callable[..., Result] = run, home: Path | None = None,
                       store=None, today: Callable[[], date] = date.today, filed: Collection[str] = ()) -> DeleteResult:
    """Finish the deletion of notes a person deleted by hand: the notice's ``rels`` (only those) are removed from the history's
    index and their deleted-list entries added, in one ``--only`` commit ``transcripts: delete`` (the same shape as ``delete_note``).
    Each entry's platform is the note's folder, its video id and title come from the copy ``HEAD`` last saved, read through the
    checker (a note it refuses, and a dropped file's, get none); a note found under another name is a rename, not a deletion,
    and is refused here. All or nothing, under the git lock, after the state check; a note that is no longer deleted by hand
    (put back, renamed, changed) refuses the whole click. A video whose note exists under another name already gets no entry.
    ``store`` (the outbox) and ``filed`` (the app's filed paths) are what the notice's scan was given, and the click looks the
    same way; ``store`` also loses the rows of what was committed."""
    with git_lock():
        return _finish_hand_delete(repo, tuple(rels), git, home, store, today, filed)


def _finish_hand_delete(repo, rels, git, home, store, today, filed) -> DeleteResult:
    verb = "Not finished"
    if not _checked(repo, rels):
        return DeleteResult(False, _hand_words(verb, "changed"))
    try:
        refused = _not_ready(repo, git, home, verb, list_needed=True)
        if refused is not None:
            return DeleteResult(False, refused)
        found = _scan_at_the_click(repo, git, store, filed)
        if found.problem is not None:
            return DeleteResult(False, _hand_words(verb, "git"))
        titles = dict(found.deleted)
        if any(rel not in titles or os.path.lexists(repo / rel) for rel in rels):
            return DeleteResult(False, _hand_words(verb, "changed"))
        entries = []
        for rel in rels:
            data = _blob(repo, git, f"HEAD:{rel}")
            entry = _entry_of(rel, _fields(rel, data) if data is not None else None, today)
            if entry is not None and find_existing(repo, entry["platform"], entry["video_id"]) is None:
                entries.append(entry)  # (a video whose note is filed under another name is not put on the list)
        rels_commit = [*rels, DELETED_LIST] if entries else list(rels)
        undo = _Undo(repo, git, home, rels_commit, [repo / DELETED_LIST] if entries else [])
        before = _head(repo, git)
    except (OSError, _GitFailed) as error:
        _keep_words(home, "git could not be asked", str(error))
        return DeleteResult(False, _hand_words(verb, "git"))
    try:
        removed = _gitp(git, repo, ["rm", "-q", "--", *rels], _COMMIT_SECONDS)
        if not _ok(removed):
            _keep_words(home, f"git rm exit code {removed.code}", removed.err, removed.out)
            raise _Refused("rm")
        for entry in entries:
            add_entry(repo, entry)
        if entries:
            added = _gitp(git, repo, ["add", "--", DELETED_LIST], _COMMIT_SECONDS)
            if not _ok(added):
                _keep_words(home, f"git add exit code {added.code}", added.err, added.out)
                raise _Refused("add the list")
        if not _commit_paths(repo, git, home, "transcripts: delete", rels_commit, before):
            raise _Refused("commit")
    except ListUnreadable:
        return DeleteResult(False, _hand_words(verb, "list" if undo.put_back() else "stuck"))
    except (_Refused, OSError, ValueError) as error:
        _keep_words(home, "a finish was put back", str(error))
        return DeleteResult(False, _hand_words(verb, "save" if undo.put_back() else "stuck"))
    _forget(store, rels_commit)
    return DeleteResult(True, f"Finished deleting: {titles[rels[0]]}." if len(rels) == 1
                        else f"Finished deleting {len(rels)} notes.")


def restore_hand_deleted(repo: Path, rels: tuple[str, ...], *, git: Callable[..., Result] = run,
                         home: Path | None = None, store=None, filed: Collection[str] = ()) -> DeleteResult:
    """Put back notes a person deleted by hand, exactly as ``HEAD`` last saved them (``git restore --source=HEAD``), nothing
    committed and the deleted list untouched. Never ``bring_back``: that is for a note deleted from the app, whose deletion
    commit it looks for. Only the notice's ``rels``; refused when a file is at one of them already, or one is no longer
    deleted by hand, or the same video is filed already under another name (as ``bring_back``); all or nothing, under the git
    lock. ``store`` and ``filed`` are what the notice's scan was given (see ``finish_hand_delete``)."""
    with git_lock():
        return _restore_hand_deleted(repo, tuple(rels), git, home, store, filed)


def _restore_hand_deleted(repo, rels, git, home, store, filed) -> DeleteResult:
    verb = "Not brought back"
    if not _checked(repo, rels):
        return DeleteResult(False, _hand_words(verb, "changed"))
    if any(os.path.lexists(repo / rel) for rel in rels):
        return DeleteResult(False, NOT_BROUGHT_BACK_PLACE)
    try:
        found = _scan_at_the_click(repo, git, store, filed)
        if found.problem is not None:
            return DeleteResult(False, _hand_words(verb, "git"))
        titles = dict(found.deleted)
        if any(rel not in titles for rel in rels):
            return DeleteResult(False, _hand_words(verb, "changed"))
        for rel in rels:  # a video filed again under another name is not restored a second time
            identity = _identity(_parsed(_blob(repo, git, f"HEAD:{rel}")))
            if (identity is not None and not identity[1].startswith(_FILE_ID)
                    and find_existing(repo, rel.partition("/")[0], identity[1]) is not None):
                return DeleteResult(False, NOT_BROUGHT_BACK_FILED)
        made = sorted({(repo / rel).parent for rel in rels if not (repo / rel).parent.exists()})
        undo = _Undo(repo, git, home, [], [repo / rel for rel in rels])
    except (OSError, _GitFailed) as error:
        _keep_words(home, "git could not be asked", str(error))
        return DeleteResult(False, _hand_words(verb, "git"))
    try:
        restored = _gitp(git, repo, ["restore", "--source=HEAD", "--worktree", "--", *rels], _COMMIT_SECONDS)
        if not _ok(restored):
            _keep_words(home, f"git restore exit code {restored.code}", restored.err, restored.out)
            raise _Refused("restore")
        if any(_deletable(repo, rel) is None for rel in rels):  # what came back is a regular file at each checked place
            raise _Refused("a restored file is not at its checked place")
    except (_Refused, OSError) as error:
        _keep_words(home, "a restore was put back", str(error))
        whole = undo.put_back()
        for folder in made:
            try:
                folder.rmdir()
            except OSError:
                pass
        return DeleteResult(False, NOT_BROUGHT_BACK_RESTORE if whole else NOT_BROUGHT_BACK_RESTORE_STUCK)
    return DeleteResult(True, f"Brought back: {titles[rels[0]]}." if len(rels) == 1 else f"Brought back {len(rels)} notes.")


def save_hand_edit(repo: Path, rels: tuple[str, ...], *, git: Callable[..., Result] = run, home: Path | None = None,
                   store=None, gone: tuple[str, ...] = (), hashes: tuple[str, ...] = (), kind: str = "") -> DeleteResult:
    """Save a person's hand changes to the history, on their click: the notice's ``rels`` (only those) are ``git add``-ed (a
    new note first) and committed with ``--only``, in one commit. ``gone`` are the old names of renamed notes among them
    (deleted in the folder, so their removal goes in the same commit). Every path must still be changed as the notice said (an
    edited or new note; an old name deleted) and no note may be bigger than a note can be; all or nothing, under the git lock,
    after the state check. ``hashes`` are the SHA-256 of each of ``rels`` as the notice's scan read it: a note that holds other
    bytes at the click changed after the notice appeared and refuses the whole click (it waits for the next notice). ``kind``
    ("edit", "new" or "rename"; the notice's own) picks the commit's subject and the reply's words; left out, they come from
    what git says of the paths. ``store`` loses the rows of what was committed."""
    with git_lock():
        return _save_hand_edit(repo, tuple(rels), tuple(gone), git, home, store, tuple(hashes), kind)


_KINDS = {"edit": (_SUBJECT_EDIT, "Saved your edit.", "Saved your edits."),
          "new": (_SUBJECT_NEW, "Saved the new note.", "Saved {} new notes."),
          "rename": (_SUBJECT_RENAME, "Saved the new name.", "Saved the new names.")}


def _save_hand_edit(repo, rels, gone, git, home, store, hashes, kind) -> DeleteResult:
    verb = "Not saved"
    everything = (*rels, *gone)
    if (not rels or not _checked(repo, everything) or any(_deletable(repo, rel) is None for rel in rels)
            or any(os.path.lexists(repo / rel) for rel in gone) or (hashes and len(hashes) != len(rels))):
        return DeleteResult(False, _hand_words(verb, "changed"))
    for rel in rels:
        try:
            too_big = (repo / rel).stat().st_size > NOTE_MAX_BYTES
        except OSError:
            return DeleteResult(False, _hand_words(verb, "changed"))
        if too_big:
            return DeleteResult(False, f"{verb}: {_shown_name(rel)} is too big to be a note, so nothing was saved.")
    if hashes and any(_sha_of(repo / rel) != digest for rel, digest in zip(rels, hashes)):
        return DeleteResult(False, _hand_words(verb, "changed"))  # a note holds other bytes than the notice showed
    try:
        refused = _not_ready(repo, git, home, verb)
        if refused is not None:
            return DeleteResult(False, refused)
        status = _gitp(git, repo, ["status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", "--",
                                   *everything], _LOCAL_SECONDS)
        if not _ok(status):
            raise _GitFailed("status did not answer")
        marks = {entry[3:]: entry[:2] for entry in status.out.split("\0") if len(entry) > 3}
        new = [rel for rel in rels if marks.get(rel) == "??"]
        if (any(rel not in new and marks.get(rel, "  ")[1:] != "M" for rel in rels)
                or any(marks.get(rel) != " D" for rel in gone)):
            return DeleteResult(False, _hand_words(verb, "changed"))
        undo = _Undo(repo, git, home, list(everything), [])
        before = _head(repo, git)
    except (OSError, _GitFailed) as error:
        _keep_words(home, "git could not be asked", str(error))
        return DeleteResult(False, _hand_words(verb, "git"))
    try:
        added = _gitp(git, repo, ["add", "--", *everything], _COMMIT_SECONDS)
        if not _ok(added):
            _keep_words(home, f"git add exit code {added.code}", added.err, added.out)
            raise _Refused("add")
        subject, one, several = _KINDS[kind if kind in _KINDS else "rename" if gone else "new" if new else "edit"]
        if not _commit_paths(repo, git, home, subject, list(everything), before):
            raise _Refused("commit")
    except (_Refused, OSError) as error:
        _keep_words(home, "a save was put back", str(error))
        return DeleteResult(False, _hand_words(verb, "save" if undo.put_back() else "stuck"))
    _forget(store, list(everything))
    return DeleteResult(True, several.format(len(rels)) if len(rels) > 1 else one)


def restore_deleted_list(repo: Path, *, git: Callable[..., Result] = run, home: Path | None = None,
                         store=None) -> DeleteResult:
    """Put the deleted list back as ``HEAD`` last saved it, for the notice about a list that cannot be read: under the git lock,
    after the state check, and never over a link or junction (nothing is written through one). Nothing is committed: the saved
    copy is what the history already holds. Refused with the design's words when ``HEAD`` has none, and put back as it was when
    that copy cannot be read either."""
    with git_lock():
        return _restore_deleted_list(repo, git, home, store)


def _restore_deleted_list(repo, git, home, store) -> DeleteResult:
    verb = "Not brought back"
    path = repo / DELETED_LIST
    try:
        refused = _not_ready(repo, git, home, verb)
        if refused is not None:
            return DeleteResult(False, refused)
        if os.path.islink(path) or os.path.isjunction(path) or (os.path.lexists(path) and not path.is_file()):
            return DeleteResult(False, NOT_BROUGHT_BACK_LINK)
        if os.path.lexists(path) and read_deleted(repo).problem is None:  # fixed by hand since the notice appeared: kept
            return DeleteResult(False, _hand_words(verb, "changed"))
        size =_git(git, repo, ["cat-file", "-s", f"HEAD:{DELETED_LIST}"], _LOCAL_SECONDS)
        if size.timed_out:
            raise _GitFailed("cat-file took too long")
        if size.code != 0:
            return DeleteResult(False, NO_SAVED_LIST)
        if int(size.out.strip()) > MAX_LIST_BYTES:
            return DeleteResult(False, NOT_BROUGHT_BACK_LIST_BOTH)
        undo = _Undo(repo, git, home, [], [path])
    except (OSError, _GitFailed, ValueError) as error:
        _keep_words(home, "git could not be asked", str(error))
        return DeleteResult(False, _hand_words(verb, "git"))
    try:
        restored = _gitp(git, repo, ["restore", "--source=HEAD", "--worktree", "--", DELETED_LIST], _COMMIT_SECONDS)
        if not _ok(restored):
            _keep_words(home, f"git restore exit code {restored.code}", restored.err, restored.out)
            raise _Refused("restore")
        if read_deleted(repo).problem is not None:
            _keep_words(home, "the last saved deleted list cannot be read either")
            return DeleteResult(False, NOT_BROUGHT_BACK_LIST_BOTH if undo.put_back() else NOT_BROUGHT_BACK_RESTORE_STUCK)
    except (_Refused, OSError) as error:
        _keep_words(home, "a restore of the list was put back", str(error))
        return DeleteResult(False, NOT_BROUGHT_BACK_RESTORE if undo.put_back() else NOT_BROUGHT_BACK_RESTORE_STUCK)
    _forget(store, [DELETED_LIST])
    return DeleteResult(True, _LIST_RESTORED)
