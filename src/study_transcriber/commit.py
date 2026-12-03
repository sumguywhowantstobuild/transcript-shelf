"""Committing the notes the tool filed, in batches, and pushing them to the transcripts backup.

``LineStore``'s outbox holds every note written and not yet committed, with the hash of the bytes written.
``flush_outbox`` commits them in one commit with plain git, taking only those notes (``commit --only``), so
something a session has staged stays staged and uncommitted. It refuses, keeping every row, while the repo is
off ``main`` or in the middle of a merge or rebase. A note that is gone, or was changed since it was filed (a
session is working on it), or is already committed, leaves the outbox without being committed.

``push_backup`` sends ``main`` to ``origin`` only when ``origin``'s push address is exactly the one in
``TRANSCRIPTS_REMOTE`` and that address has been shown to be a private GitHub repository (``backup_privacy``; the
``PrivacyGate`` keeps a private or public answer until the address changes or the next start, and asks again after an
``unknown`` one). It never prompts and never waits longer than a minute, and a failure is an answer, not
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
person deleted or changed by hand; the tool never stages, commits or restores them.
"""

import hashlib
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from study_transcriber import net, rules
from study_transcriber.checker import inside
from study_transcriber.deleted import FILE as DELETED_LIST
from study_transcriber.note import clean_line
from study_transcriber.proc import Result, run
from study_transcriber.repo import MARKER, _front_matter_value, note_path
from study_transcriber.settings import GITHUB_NAME, GITHUB_OWNER, Settings

PUSH_SECONDS = 60
LS_REMOTE_SECONDS = 60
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


def flush_outbox(store, settings: Settings, git: Callable[..., Result] = run) -> FlushResult:
    """Commit the pending notes in one commit, or say why not. ``store`` is the ``LineStore`` that holds the
    outbox."""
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


def _keep_words(home: Path, what: str, *texts: str) -> None:
    """Git's own words about something that did not go through, kept for whoever looks into it: ``commit-failure.log`` in
    the working folder, replaced each time and cut short. Never shown in the window, and never able to stop the worker."""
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
    """Keeps ``backup_privacy``'s answer for the address it was asked about: a "private", "public" or "not_github" answer
    stands until the address changes (or the tool starts again: the gate lives as long as the worker), and an "unknown" one
    is asked again each time, so a start while offline only delays the backup.

    With ``submit`` (the background thread's), the check runs there and the thread that asks (the worker) never waits for
    it: asking starts the check and answers None ("not yet"); asking again answers once the check is in. ``ready()`` says
    that a check has finished and has not been read yet, so the worker can ask again at its next idle moment and send
    what is waiting. ``cwd`` is the transcripts repo (the probe runs with its git configuration)."""

    def __init__(self, github: Callable[..., net.Response] = net.github, git: Callable[..., Result] = run,
                 submit: Callable[[Callable[[], object]], object] | None = None, cwd: Path | None = None) -> None:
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
        if self._answer is not None and remote == self._remote:
            return self._answer
        if remote != self._remote:  # asking about another address ends the first one's answer: no coming back to it
            self._remote = self._answer = None
        if self._submit is None:
            return self._keep(remote, backup_privacy(remote, self._github, self._git, self._cwd))
        if self._pending is not None and self._pending[0] == remote:
            ticket = self._pending[1]
            if not ticket.done:
                return None
            self._pending = None
            if ticket.error is not None:
                raise ticket.error
            return self._keep(remote, ticket.result)
        # nothing is being checked for this address (or an older address was): start its check, and say "not yet"
        github, git, cwd = self._github, self._git, self._cwd
        self._pending = (remote, self._submit(lambda: backup_privacy(remote, github, git, cwd)))
        return None

    def finished(self) -> object | None:
        """The ticket of a check that has finished and whose answer has not been taken yet, or None. The worker remembers
        which ticket it has already acted on, so one finished check that a push cannot use (``origin`` is not the address
        any more) makes one more try, not one every idle moment."""
        pending = self._pending
        return pending[1] if pending is not None and pending[1].done else None

    def ready(self) -> bool:
        """A check has finished and its answer has not been taken yet."""
        return self.finished() is not None

    def _keep(self, remote: str, answer: str) -> str:
        self._remote, self._answer = (remote, answer) if answer != "unknown" else (None, None)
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
    push starts."""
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
    """Notes a person changed in the working folder and a session has not yet committed. ``deleted``: note paths shown
    deleted. ``changed``: ``(path, title)`` of notes changed after the tool filed them. ``problem`` is set when git
    could not say (then nothing else is meaningful, and the window shows nothing new)."""

    deleted: tuple[str, ...]
    changed: tuple[tuple[str, str], ...]
    problem: str | None


def hand_changes(repo: Path, git: Callable[..., Result] = run,
                 pending: Sequence[tuple[str, str]] = ()) -> HandChanges:
    """Look (one ``git status``, nothing else) for notes under a platform folder that are deleted in the working tree, or
    changed or new there and not what the outbox says the tool filed (``pending``: its ``(rel, sha256)`` rows). A
    deletion or a change a session has staged is the session's own work and is not reported. The tool never stages,
    commits or restores anything it finds here."""
    try:
        status = _git(git, repo, ["status", "--porcelain", "-z", "--untracked-files=all", "--no-renames", "--",
                                  *rules.PLATFORMS], _LOCAL_SECONDS)
    except OSError as error:
        return HandChanges((), (), f"git could not be run ({type(error).__name__})")
    if status.timed_out or status.code != 0:
        return HandChanges((), (), "git status did not answer")
    recorded = dict(pending)
    deleted: list[str] = []
    changed: list[tuple[str, str]] = []
    for entry in status.out.split("\0"):
        marks, rel = entry[:2], entry[3:]
        if len(entry) < 4 or not is_note_path(rel):
            continue
        path = note_path(repo, rel)  # a path git lists is still a stored path: it reaches a file only through here
        if path is None:
            continue
        if marks[1] == "D":
            deleted.append(rel)
        elif marks[1] == "M" or marks == "??":
            if rel in recorded and _sha_of(path) == recorded[rel]:
                continue  # exactly what the tool filed and has not committed yet
            changed.append((rel, _title_of(path, rel)))
    return HandChanges(tuple(sorted(deleted)), tuple(sorted(changed)), None)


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
