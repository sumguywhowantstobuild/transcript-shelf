"""Committing the notes the tool filed, in batches, and pushing them to the transcripts backup.

``LineStore``'s outbox holds every note written and not yet committed, with the hash of the bytes written.
``flush_outbox`` commits them in one commit with plain git, taking only those notes (``commit --only``), so
something a session has staged stays staged and uncommitted. It refuses, keeping every row, while the repo is
off ``main`` or in the middle of a merge or rebase. A note that is gone, or was changed since it was filed (a
session is working on it), or is already committed, leaves the outbox without being committed.

``push_backup`` sends ``main`` to ``origin`` only when ``origin``'s push address is exactly the one in
``TRANSCRIPTS_REMOTE``. It never prompts and never waits longer than a minute, and a failure is an answer, not
an exception: the worker carries on and the commits stay local. The tool never pulls, fetches or forces.

Every git call is an argument list (no shell) with the notes after ``--``.
"""

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from study_transcriber.proc import Result, run
from study_transcriber.settings import Settings

PUSH_SECONDS = 60
_LOCAL_SECONDS = 30  # status, log, rev-parse: local and quick
_COMMIT_SECONDS = 60  # a commit can run the repo's hooks
_IN_PROGRESS = ("MERGE_HEAD", "rebase-merge", "rebase-apply")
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


@dataclass(frozen=True)
class PushResult:
    state: str  # "pushed" | "nothing" | "pending" | "needs_you" | "off"
    ahead: int  # local commits that GitHub does not have (after the push, when it worked)
    message: str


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
        problem = _state_problem(repo, git)
        if problem:
            return FlushResult([], dropped, f"commit: {problem}")
        keep: list[str] = []
        for rel, sha256 in pending:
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
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **(extra_env or {})}
    return git(["git", "-C", str(repo), *args], env=env, timeout=timeout)


def _state_problem(repo: Path, git: Callable[..., Result]) -> str | None:
    """Why the repo cannot take a commit right now, or None."""
    top = _git(git, repo, ["rev-parse", "--absolute-git-dir"], _LOCAL_SECONDS)
    if top.code != 0 or not top.out.strip():
        return f"git could not read the transcripts repo ({_first_line(top.err) or 'no answer'}). The notes are kept."
    gitdir = Path(top.out.strip())
    if any((gitdir / marker).exists() for marker in _IN_PROGRESS):
        return ("a merge or rebase is in progress in the transcripts repo. "
                "The notes are kept and committed after it ends.")
    branch = _git(git, repo, ["symbolic-ref", "--short", "-q", "HEAD"], _LOCAL_SECONDS)
    name = branch.out.strip()
    if branch.code == 0 and name == "main":
        return None
    where = f"on branch '{name}'" if branch.code == 0 and name else "not on a branch"
    return f"the transcripts repo is {where}, not 'main'. The notes are kept and committed once it is back on 'main'."


def _leaves_outbox(repo: Path, rel: str, sha256: str, git: Callable[..., Result]) -> str | None:
    """Why this note is not committed by the tool, or None when it should be."""
    try:
        data = (repo / rel).read_bytes()
    except FileNotFoundError:
        return "the file is gone"
    except OSError:
        raise _Unreadable(rel) from None
    if hashlib.sha256(data).hexdigest() != sha256:
        return "changed since it was filed; left for the session that edited it"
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
    message = f"transcripts: file {len(rels)} videos"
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


def push_backup(settings: Settings, git: Callable[..., Result] = run) -> PushResult:
    """Send ``main`` to ``origin`` when there is something to send and the address is the expected one."""
    expected = settings.transcripts_remote
    if not expected:
        return PushResult("off", 0, "")
    repo = settings.transcripts
    ahead = 0
    try:
        ahead = _ahead(repo, git)
        # --all: a push goes to every push address of origin, so every one must be the expected address
        address = _git(git, repo, ["remote", "get-url", "--push", "--all", "origin"], _LOCAL_SECONDS)
        if address.code != 0:
            return PushResult("needs_you", ahead, "backup needs you: the transcripts repo has no 'origin' to send "
                              "to, so nothing was sent. Notes keep saving here.")
        addresses = address.out.splitlines()
        if not addresses or any(line != expected for line in addresses):
            return PushResult("needs_you", ahead, "backup needs you: the transcripts repo's push address is not "
                              "the one in TRANSCRIPTS_REMOTE, so nothing was sent. Notes keep saving here.")
        if ahead == 0:
            return PushResult("nothing", 0, "")
        sent = _git(git, repo, ["push", "origin", "main"], PUSH_SECONDS, {"GCM_INTERACTIVE": "never"})
    except OSError as error:
        reason = _first_line(str(error)) or type(error).__name__
        return PushResult("pending", ahead, _pending(f"git could not be run: {reason}"))
    if sent.timed_out:
        return PushResult("pending", ahead, _pending("it took too long"))
    if sent.code == 0:
        return PushResult("pushed", 0, "")
    if any(sign in sent.err.lower() for sign in _NETWORK_SIGNS):
        return PushResult("pending", ahead, _pending("the network did not answer"))
    return PushResult("needs_you", ahead, "backup needs you: GitHub did not accept the push. Follow the fix-up "
                      "steps in how-to.md in the transcripts repo.")


def _pending(reason: str) -> str:
    return (f"backup: the push did not go through ({reason}). "
            "It will try again after the next batch and at the next start.")


def _ahead(repo: Path, git: Callable[..., Result]) -> int:
    """How many commits on local ``main`` GitHub does not have. Before anything was ever pushed there is no
    ``origin/main`` here, and then every commit counts. A repo with no ``main`` yet has none."""
    known = _git(git, repo, ["rev-parse", "--verify", "--quiet", "refs/remotes/origin/main"], _LOCAL_SECONDS)
    span = "origin/main..main" if known.code == 0 else "main"
    counted = _git(git, repo, ["rev-list", "--count", span, "--"], _LOCAL_SECONDS)
    try:
        return int(counted.out.strip()) if counted.code == 0 else 0
    except ValueError:
        return 0
