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

Every git call is an argument list (no shell) with the notes after ``--``.

Only a note (``<platform>/<name>.md``) and the deleted list (``deleted.json`` at the top) are ever committed: any
other row in the outbox is dropped, never committed. ``hand_changes`` looks, without touching anything, for notes a
person deleted or changed by hand; the tool never stages, commits or restores them.
"""

import hashlib
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from study_transcriber import net, rules
from study_transcriber.checker import inside
from study_transcriber.deleted import FILE as DELETED_LIST
from study_transcriber.note import clean_line
from study_transcriber.proc import Result, run
from study_transcriber.repo import _front_matter_value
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
        problem, paused = _state_problem(repo, git)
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
        failed = _commit(repo, keep, git)
        if failed:
            return FlushResult([], dropped, f"commit: commit failed: {failed}", unreadable)
    except OSError as error:
        reason = _first_line(str(error)) or type(error).__name__
        return FlushResult([], dropped, f"commit: git could not be run ({reason})", unreadable)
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


def _state_problem(repo: Path, git: Callable[..., Result]) -> tuple[str | None, tuple[str, str] | None]:
    """Why the repo cannot take a commit right now (None when it can), and, when a person's merge, rebase or other
    branch is the reason, what that is."""
    top = _git(git, repo, ["rev-parse", "--absolute-git-dir"], _LOCAL_SECONDS)
    if top.code != 0 or not top.out.strip():
        why = _first_line(top.err) or "no answer"
        return f"git could not read the transcripts repo ({why}). The notes are kept.", None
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
    try:
        data = (repo / rel).read_bytes()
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


def _commit(repo: Path, rels: list[str], git: Callable[..., Result]) -> str | None:
    """Add and commit exactly these notes. None when it worked, else the first line of why not."""
    added = _git(git, repo, ["add", "--", *rels], _COMMIT_SECONDS)
    if added.timed_out or added.code != 0:
        return _why(added)
    notes = sum(1 for rel in rels if rel != DELETED_LIST)
    message = f"transcripts: file {notes} videos" if notes else "transcripts: update the deleted list"
    committed = _git(git, repo, ["commit", "--only", "-m", message, "--", *rels], _COMMIT_SECONDS)
    if committed.timed_out or committed.code != 0:
        return _why(committed)
    return None


def _why(result: Result) -> str:
    if result.timed_out:
        return "git took too long"
    return _first_line(result.err) or _first_line(result.out) or f"exit code {result.code}"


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

    def __call__(self, remote: str) -> str | None:
        if self._answer is not None and remote == self._remote:
            return self._answer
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

    def ready(self) -> bool:
        """A check has finished and its answer has not been taken yet."""
        return self._pending is not None and self._pending[1].done

    def _keep(self, remote: str, answer: str) -> str:
        self._remote, self._answer = (remote, answer) if answer != "unknown" else (None, None)
        return answer


def push_backup(settings: Settings, git: Callable[..., Result] = run,
                on_sending: Callable[[int], None] | None = None,
                privacy: Callable[[str], str] | None = None) -> PushResult:
    """Send ``main`` to the backup when there is something to send, ``origin``'s push address is exactly the one in
    ``TRANSCRIPTS_REMOTE`` and that address is a private GitHub repository. ``privacy`` answers for an address (the
    worker's ``PrivacyGate``, which may say None for "not yet"); without one the check is made afresh each call. The push
    goes to the verified address itself (``git push -- <address> main``), after ``origin``'s address has been read again
    and found unchanged since the check, so what the check approved is what receives the notes. ``on_sending`` hears how
    many notes are going out, just before the push starts."""
    expected = settings.transcripts_remote
    if not expected:
        return PushResult("off", 0, "")
    repo = settings.transcripts
    check = privacy if privacy is not None else (lambda remote: backup_privacy(remote, git=git, cwd=repo))
    ahead = notes = 0
    try:
        ahead = _ahead(repo, git)
        notes = _notes_ahead(repo, git) if ahead else 0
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
        if ahead == 0:
            return PushResult("nothing", 0, "")
        # The check can have taken a while: the address is read again right before the push, and the push goes to the
        # address that was verified, not to whatever ``origin`` has become.
        changed = _address_problem(repo, git, expected, ahead, notes)
        if changed is not None:
            return changed
        if on_sending is not None:
            on_sending(notes)
        sent = _git(git, repo, ["push", "--", expected, "main"], PUSH_SECONDS, {"GCM_INTERACTIVE": "never"})
    except OSError as error:
        reason = _first_line(str(error)) or type(error).__name__
        return PushResult("pending", ahead, _pending(f"git could not be run: {reason}"), notes)
    if sent.timed_out:
        return PushResult("pending", ahead, _pending("it took too long"), notes)
    if sent.code == 0:
        # What a push to ``origin`` by name would have recorded: GitHub now has ``main`` as it is here.
        _git(git, repo, ["update-ref", "refs/remotes/origin/main", "refs/heads/main"], _LOCAL_SECONDS)
        return PushResult("pushed", 0, "")
    if any(sign in sent.err.lower() for sign in _NETWORK_SIGNS):
        return PushResult("pending", ahead, _pending("the network did not answer"), notes)
    return PushResult("needs_you", ahead, "backup needs you: GitHub did not accept the push. Follow the fix-up "
                      "steps in how-to.md in the transcripts repo.", notes, "refused")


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


def _pending(reason: str) -> str:
    return (f"backup: the push did not go through ({reason}). "
            "It will try again after the next batch and at the next start.")


def _ahead(repo: Path, git: Callable[..., Result]) -> int:
    """How many commits on local ``main`` GitHub does not have. Before anything was ever pushed there is no
    ``origin/main`` here, and then every commit counts. A repo with no ``main`` yet has none."""
    counted = _git(git, repo, ["rev-list", "--count", _span(repo, git), "--"], _LOCAL_SECONDS)
    try:
        return int(counted.out.strip()) if counted.code == 0 else 0
    except ValueError:
        return 0


def _span(repo: Path, git: Callable[..., Result]) -> str:
    """The commits GitHub does not have: after ``origin/main``, or every commit before the first push."""
    known = _git(git, repo, ["rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"], _LOCAL_SECONDS)
    return "origin/main..main" if known.code == 0 else "main"


def _notes_ahead(repo: Path, git: Callable[..., Result]) -> int:
    """How many transcript notes the commits GitHub does not have add (files outside the platform folders, such as
    the README, are not notes). 0 when git cannot say: the count is only words for the window."""
    listed = _git(git, repo, ["log", "--format=", "--name-only", "--diff-filter=A", "--no-renames", _span(repo, git),
                              "--"], _LOCAL_SECONDS)
    if listed.code != 0:
        return 0
    return len({path for path in listed.out.splitlines() if _NOTE_PATH.fullmatch(path.strip())})


def is_note_path(rel: str) -> bool:
    """Whether ``rel`` has the shape of a transcript note's path: one platform folder, then the note."""
    return _NOTE_PATH.fullmatch(rel) is not None


def _committable(repo: Path, rel: str) -> bool:
    """A row the tool may commit: a note, or the deleted list at the top, and (links and junctions followed) inside the
    repo. Anything else leaves the outbox without being committed."""
    return (rel == DELETED_LIST or is_note_path(rel)) and inside(repo, rel) is not None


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
        if len(entry) < 4 or not is_note_path(rel) or inside(repo, rel) is None:
            continue
        if marks[1] == "D":
            deleted.append(rel)
        elif marks[1] == "M" or marks == "??":
            if rel in recorded and _sha_of(repo / rel) == recorded[rel]:
                continue  # exactly what the tool filed and has not committed yet
            changed.append((rel, _title_of(repo / rel, rel)))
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
