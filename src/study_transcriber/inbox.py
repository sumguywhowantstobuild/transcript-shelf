"""Collecting the links shared from the phone: the laptop reads the phone inbox (a private GitHub repository whose open
issues are the shares), adds each link to the line exactly once and closes the issue.

``collect`` is the whole of one check and touches no widget.

Before the list, the inbox itself is looked at (``GET /repos/<inbox>``): only an answer that says ``"private": true`` lets
a check go on, because anyone can open an issue in a public repository.

For each open issue, in the order GitHub lists them:

1. If its receipt is already in the line's ``inbox_receipts`` (keyed by GitHub's global issue ``id``, so it holds across a
   renamed inbox and a number used again by a new one), the link is not added again: the issue is only closed.
2. Otherwise the first link in the title, else in the body, is added with its receipt in one transaction
   (``LineStore.add_from_inbox``), and only then is the issue closed. A stop between the two leaves the receipt, and the next
   check finds it and closes the issue. A close that fails (any answer that is not a success, or no answer) leaves the issue
   open for the next check, which sees its receipt; there is no table of closes still owed. A close that gets no answer at
   all ends the closing for that check (a connection that stopped would cost 20 seconds for each of the rest, on the one
   background thread everything else shares); the shares still to come are added and recorded.
3. An issue with no link in it is left open and handed back in ``Collected.skipped`` (its id and number, never its words).

GitHub's list of open issues lags new and just-closed issues by seconds (seen 2026-11-25), so a list is never taken as
final: every check reads it again, and an issue just closed that is still listed is, by its receipt, only closed again.
Every page is read before anything is closed, because closing an issue moves the later ones up a page.

The title and body are strangers' text. They are read only for a link that passes ``linkline.valid_link``; nothing else of
them is kept, shown or logged. The laptop key is passed in, used for the calls ``net.github`` makes, and kept nowhere; it
is in no result.

``InboxChecks`` runs ``collect`` on the background thread (``background.py``) one check at a time, every five minutes and
whenever asked; the window polls it on its own timer and draws what comes back.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from study_transcriber import background, credential, net
from study_transcriber.linkline import valid_link
from study_transcriber.settings import Settings, is_inbox_name

BODY_LIMIT = 64 * 1024  # characters of a title or body read for a link
PAGE_LIMIT = 10  # pages of 100 a check reads (the rest are read at the next check, after these are closed)
CHECK_SECONDS = 5 * 60
_TRIM = ")]>.,;!?\"'"  # what a link is not given to end with when it ends a sentence
_SCHEME = re.compile(r"https?://", re.IGNORECASE | re.ASCII)
# The ``Link`` header: ``<address>; rel="next", <address>; rel="last"``. Each address is followed by its parameters.
_LINK_PART = re.compile(r"<([^<>]*)>([^<]*)")
_REL = re.compile(r'(?:^|;)\s*rel\s*=\s*(?:"([^"]*)"|([^\s;",]+))', re.IGNORECASE)
_HEADER_LIMIT = 8192
_CLOSE = {"state": "closed", "state_reason": "completed"}
# Who may share: the owner of the inbox and the people the owner gave access (GitHub's ``author_association``). An issue made
# with the owner's own fine-grained key comes back ``OWNER`` (seen live 2026-11-25).
_TRUSTED = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
_LINK_LIMIT = 2048  # ``linkline``'s limit: a longer run is not a link, so it is never scanned for trimming


@dataclass(frozen=True)
class Collected:
    """What one check did. ``added`` links went into the line; ``closed`` issues were closed (also ones whose link was
    already received); ``skipped`` is ``(issue id, issue number)`` for each open issue with no link, in list order.
    ``problem`` is None, or why the inbox could not be read: "offline", "refused", "unreachable", "busy" or "public" (the
    inbox is not private: nothing was listed, added or closed), or "cant_close" (the list was read and the shares were
    collected, but the key may not close issues; the window turns each into words). A close that failed in any other way
    is not a problem: that issue is closed at the next check."""

    added: int
    closed: int
    skipped: tuple[tuple[int, int], ...]
    problem: str | None
    outsiders: tuple[tuple[int, int], ...] = ()  # the same, for issues not made by the inbox's owner or team: never collected


def collect(store, settings: Settings, key: str, github: Callable[..., net.Response] = net.github) -> Collected:
    """One check of the inbox ``settings.inbox_repo`` with the laptop ``key``, as the module's words describe. ``store`` is
    the line (``LineStore``). Nothing is done for an inbox name that is not ``owner/name``; a key that is not the shape of a
    GitHub key is "refused" without a call."""
    repo = settings.inbox_repo
    if not is_inbox_name(repo):
        return Collected(0, 0, (), None)
    if not net.valid_key(key):
        return Collected(0, 0, (), "refused")
    unsafe = _private(repo, key, github)  # anyone can open an issue in a public repository: it is never read
    if unsafe is not None:
        return Collected(0, 0, (), unsafe)
    listed = _list(repo, key, github)
    if isinstance(listed, str):
        return Collected(0, 0, (), listed)
    added = closed = 0
    skipped: list[tuple[int, int]] = []
    outsiders: list[tuple[int, int]] = []
    seen: set[int] = set()
    closing = True  # off for the rest of the check once a close gets no answer at all, or is rate limited
    cant_close = limited = False
    for item in listed:
        if not isinstance(item, dict) or "pull_request" in item:  # a pull request is not a share
            continue
        issue_id, number = item.get("id"), item.get("number")
        if not _counting_number(issue_id) or not _counting_number(number) or issue_id in seen:
            continue
        seen.add(issue_id)  # pages can overlap when issues move between reads
        author = item.get("author_association")
        if not isinstance(author, str) or author not in _TRUSTED:  # someone else's: not added, not recorded, not closed
            outsiders.append((issue_id, number))
            continue
        if not store.has_receipt(issue_id):
            link = find_link(item.get("title"), item.get("body"))
            if link is None:
                skipped.append((issue_id, number))
                continue
            if store.add_from_inbox(link, issue_id, repo, number) == "added":
                added += 1
        if closing:
            result = _close(repo, number, key, github)
            if result == "closed":
                closed += 1
            elif result == "refused":
                cant_close = True
            elif result in ("no answer", "limited"):
                closing = False  # the rest stay open, and the next check closes them through their receipts
                limited = limited or result == "limited"
    problem = "busy" if limited else "cant_close" if cant_close else None
    return Collected(added, closed, tuple(skipped), problem, tuple(outsiders))


def find_link(title: object, body: object) -> str | None:
    """The first link in the title, else in the body: the first run of characters with no white space that starts
    ``http://`` or ``https://``, with a sentence's closing marks trimmed off its end, and only if it passes the same
    rules as a pasted link (``valid_link``). A text whose first such run does not pass has no link (the body is then
    tried). At most the first 64 KB of each is read; a run the cut would split is never taken."""
    for text in (title, body):
        found = _first_link(text)
        if found is not None:
            return found
    return None


def _first_link(text: object) -> str | None:
    if not isinstance(text, str):
        return None
    read = text[:BODY_LIMIT]
    runs = read.split()
    if len(text) > BODY_LIMIT and not read[-1:].isspace() and not text[BODY_LIMIT].isspace():
        runs = runs[:-1]  # the cut fell inside the last run
    for run in runs:
        if _SCHEME.match(run):
            if len(run) > _LINK_LIMIT + 1:  # no link this long (one more, for a mark that is trimmed off its end)
                return None
            url = _trimmed(run)
            return url if valid_link(url) and not url.startswith("-") and _has_a_real_host(url) else None
    return None


def _trimmed(run: str) -> str:
    """``run`` without the marks a sentence puts after a link. A closing ``)`` or ``]`` is the sentence's only when the link
    holds more of them than it has opening ones, so ``.../a_(b)`` keeps its bracket and ``(see https://x.com/a)`` loses
    the one that is not its own."""
    round_closers, round_openers = run.count(")"), run.count("(")
    square_closers, square_openers = run.count("]"), run.count("[")
    end = len(run)  # one scan of the end, one slice
    while end and run[end - 1] in _TRIM:
        mark = run[end - 1]
        if mark == ")":
            if round_closers <= round_openers:
                break
            round_closers -= 1
        elif mark == "]":
            if square_closers <= square_openers:
                break
            square_closers -= 1
        end -= 1
    return run[:end]


def _has_a_real_host(url: str) -> bool:
    """The shape of an address worth fetching: http or https, a host name of dotted parts (so ``http://a``, a bare word
    left of a space, is not one), a port that is a port, and no user information."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port  # noqa: B018  (a port that is not a number or is out of range raises)
    except ValueError:
        return False
    return (parts.scheme in ("http", "https") and host is not None and "@" not in parts.netloc and "." in host
            and all(host.split(".")))


def _counting_number(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _no_answer(error: net.NetError) -> str:
    return "unreachable" if error.status is not None else "offline"  # a refused redirect: the name moved


def _private(repo: str, key: str, github: Callable[..., net.Response]) -> str | None:
    """None when GitHub says the inbox is private; else why it must not be read: "public", or the problem the call had (an
    answer that does not say, either way, is "busy": nothing is collected on a guess)."""
    try:
        answer = github("GET", f"/repos/{repo}", key)
    except net.NetError as error:
        return _no_answer(error)
    problem = _problem(answer.status, answer.headers)
    if problem is not None:
        return problem
    found = answer.json.get("private") if isinstance(answer.json, dict) else None
    if found is True:
        return None
    return "public" if found is False else "busy"


def _list(repo: str, key: str, github: Callable[..., net.Response]) -> list | str:
    """Every open issue (at most ``PAGE_LIMIT`` pages), or the problem that stopped the listing."""
    path = f"/repos/{repo}/issues?state=open&per_page=100"
    items: list = []
    for _ in range(PAGE_LIMIT):
        try:
            answer = github("GET", path, key)
        except net.NetError as error:
            return _no_answer(error)
        problem = _problem(answer.status, answer.headers)
        if problem is not None:
            return problem
        if not isinstance(answer.json, list):
            return "busy"
        items += answer.json
        path = _next_path(answer.headers.get("link"))
        if path is None:
            break
    return items


def _limited(status: int, headers: dict[str, str]) -> bool:
    """GitHub is slowing the key down: a 429, or a 403 that says so, either by a quota that is used up or (the secondary
    limit, with quota left) by a ``retry-after``. Not a refusal of the key."""
    return status == 429 or (status == 403 and (headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers))


def _problem(status: int, headers: dict[str, str]) -> str | None:
    if status == 200:
        return None
    if status == 401:
        return "refused"
    if _limited(status, headers) or 500 <= status < 600:
        return "busy"
    if status == 403:
        return "unreachable"
    if 400 <= status < 500:
        return "unreachable"
    return "busy"


def _next_path(header: object) -> str | None:
    """The path of the ``rel="next"`` page when its address is exactly GitHub's API (``https://api.github.com/`` and then a
    path ``net.github`` accepts); None for no next page, and for any other address (the listing then ends here)."""
    if not isinstance(header, str) or len(header) > _HEADER_LIMIT:
        return None
    for found in _LINK_PART.finditer(header):
        rel = _REL.search(found.group(2))
        if rel is not None and "next" in (rel.group(1) or rel.group(2) or "").lower().split():
            address = found.group(1)
            if not address.startswith(net._API_ORIGIN + "/"):
                return None
            path = address[len(net._API_ORIGIN):]
            try:
                net._github_url(path)
            except ValueError:
                return None
            return path
    return None


def _close(repo: str, number: int, key: str, github: Callable[..., net.Response]) -> str:
    """"closed"; "refused" (the key may not close it: 401, 404, or a 403 that is not a rate limit); "limited" (GitHub is slowing
    the key down: no more writes this check); "no answer" (the call got none, so the rest would wait for nothing too); or
    "left" (any other answer: tried again at the next check)."""
    try:
        answer = github("PATCH", f"/repos/{repo}/issues/{number}", key, _CLOSE)
    except net.NetError:
        return "no answer"
    if 200 <= answer.status < 300:
        return "closed"
    if _limited(answer.status, answer.headers):
        return "limited"
    if answer.status in (401, 403, 404):
        return "refused"
    return "left"


# ---- running the checks ------------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Outcome:
    """What one scheduled check found. ``route`` is whether an inbox was set when it began, ``key`` whether a laptop key was
    stored (no key, or one that could not be read: nothing was asked of GitHub), ``inbox`` the ``owner/name`` it used, and
    ``collected`` what ``collect`` returned (None when there was no route or no key)."""

    route: bool
    key: bool
    inbox: str
    collected: Collected | None


class InboxChecks:
    """One check at a time on the background thread: when the window polls and one is due (the first poll, then five
    minutes after the last finished), or asked for with ``trigger``. A request made while one is out is remembered as one
    pending check and runs when that one finishes. Touches no widget, and holds no Qt object.

    ``settings`` gives the settings in force (None when they could not be read), read at the start of each check, so a Save
    that changes the inbox is used by the next one. The key is loaded inside the job, on the background thread, and passed to
    ``collect``: it is held nowhere else. ``poll(now)`` is called on the window's timer with a clock that only moves forward;
    it returns the ``Outcome`` of a check that has just finished (or, with no inbox set, of the check that was skipped), else
    None. A job that fails with an error of its own is dropped: the next check is in five minutes."""

    def __init__(self, store, settings: Callable[[], Settings | None], *,
                 submit: Callable[[Callable[[], object]], background.Ticket] = background.submit,
                 load_key: Callable[[], str | None] = credential.load,
                 github: Callable[..., net.Response] = net.github,
                 collect: Callable[..., Collected] = collect, interval: float = CHECK_SECONDS) -> None:
        self._store = store
        self._settings = settings
        self._submit = submit
        self._load_key = load_key
        self._github = github
        self._collect = collect
        self._interval = interval
        self._ticket: background.Ticket | None = None
        self._pending = False
        self._due: float | None = None  # None: the first check is due at the first poll

    def busy(self) -> bool:
        """Whether a check is out (started and not yet read by ``poll``)."""
        return self._ticket is not None

    def trigger(self) -> None:
        """Ask for a check at the next ``poll``; any number of asks while one is out make one more check."""
        self._pending = True

    def seconds_until_check(self, now: float) -> float | None:
        """Seconds from ``now`` (the clock ``poll`` is given) to the next check: 0 when one is due or asked for, never less;
        None while one is out (the setup pages count down from this and say "Checking…" then)."""
        if self._ticket is not None:
            return None
        if self._pending or self._due is None:
            return 0.0
        return max(0.0, self._due - now)

    def poll(self, now: float) -> Outcome | None:
        ticket = self._ticket
        if ticket is not None:
            if not ticket.done:
                return None
            self._ticket = None
            self._due = now + self._interval
            finished = None if ticket.error is not None else ticket.result
            if self._pending:
                self._pending = False
                started = self._start(now)
                return started if started is not None else finished
            return finished
        if self._pending or self._due is None or now >= self._due:
            self._pending = False
            return self._start(now)
        return None

    def _start(self, now: float) -> Outcome | None:
        settings = self._settings()
        repo = settings.inbox_repo if settings is not None else ""
        if not repo:
            self._due = now + self._interval
            return Outcome(False, False, "", None)
        try:
            self._ticket = self._submit(self._job(settings, repo))
        except RuntimeError:  # the background thread has been stopped (the app is closing)
            self._due = now + self._interval
        return None

    def _job(self, settings: Settings, repo: str) -> Callable[[], Outcome]:
        store, load_key, github, collect_ = self._store, self._load_key, self._github, self._collect

        def job() -> Outcome:  # runs on the background thread
            try:
                key = load_key()
            except credential.CredentialError:  # Settings already speaks about the key
                key = None
            if not key:
                return Outcome(True, False, repo, None)
            return Outcome(True, True, repo, collect_(store, settings, key, github))
        return job
