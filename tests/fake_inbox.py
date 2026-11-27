"""A stand-in for ``net.github`` that serves a phone inbox: open issues in pages, closes, statuses and failures from a
script. It has ``net.github``'s signature, is passed through ``collect``'s ``github=`` parameter, never opens a socket and
never changes an address (Task 14).

Its shapes follow GitHub's REST documentation for issues (an issue is an object with ``id``, ``number``, ``title``,
``body`` that can be null, ``state`` and, for a pull request, a ``pull_request`` object); the page links are the ones
``Link`` headers carry (``<https://api.github.com/...>; rel="next"``, comma-separated); a refused call answers
``{"message": ..., "documentation_url": ...}``. No live call made them: nothing here reaches the internet.

It is built on ``FakeGitHub`` (``fake_github.py``), so the test suite's end-of-test drain lets go of a held-up call.
"""

import re
from pathlib import Path

from fake_github import FakeGitHub, response

from study_transcriber import net
from study_transcriber.settings import Settings

ORIGIN = "https://api.github.com"
_LIST = re.compile(r"/repos/(?P<repo>[^/?]+/[^/?]+)/issues\?state=open&per_page=100(?:&page=(?P<page>\d+))?")
_REPO = re.compile(r"/repos/(?P<repo>[^/?]+/[^/?]+)")
_ONE = re.compile(r"/repos/(?P<repo>[^/?]+/[^/?]+)/issues/(?P<number>\d+)")
_MISSING = {"message": "Not Found", "documentation_url": "https://docs.github.com/rest", "status": "404"}
_LIMIT = {"message": "API rate limit exceeded", "documentation_url": "https://docs.github.com/rest"}


def make_settings(tmp_path: Path, repo: str = "owner/inbox", keep_as: str = "library", keys_expire_on=None) -> Settings:
    """Settings as the tool reads them, with the phone parts set (no file is written)."""
    return Settings(transcripts=tmp_path / "t", transcripts_remote="", engine=tmp_path / "e", ytdlp=tmp_path / "y",
                    word_list="", home=tmp_path, inbox_repo=repo, keys_expire_on=keys_expire_on, keep_as=keep_as)


def issue(id: int, number: int, title: str = "", body: str | None = None, pull: bool = False,
          association: str = "OWNER") -> dict:
    """An open issue. ``association`` is GitHub's ``author_association``: an issue made with the owner's own key comes back
    ``OWNER`` (seen live 2026-11-25); an outsider's is ``NONE`` or ``CONTRIBUTOR``."""
    found = {"id": id, "number": number, "title": title, "body": body, "state": "open", "author_association": association}
    if pull:
        found["pull_request"] = {"url": f"{ORIGIN}/repos/o/i/pulls/{number}"}
    return found


def rate_limited() -> net.Response:
    return response(403, _LIMIT, {"x-ratelimit-remaining": "0"})


def secondary_limited() -> net.Response:
    """GitHub's secondary rate limit: a 403 with a ``retry-after`` and quota still left."""
    return response(403, {"message": "You have exceeded a secondary rate limit.",
                          "documentation_url": "https://docs.github.com/rest"},
                    {"retry-after": "60", "x-ratelimit-remaining": "4000"})


class FakeInbox(FakeGitHub):
    """``issues`` is the inbox's open issues, in the order GitHub would list them. ``page_size`` makes pages of that
    many (the real one is 100). ``stale`` keeps an issue that was just closed in the first page for that many more
    reads (GitHub's open list was seen to lag by seconds). ``list_answers`` and ``close_answers`` are queues of what the
    next list or close call answers instead (a Response, or an exception to raise); an empty queue means the normal
    answer. ``next_link`` replaces the address the ``Link`` header gives for the next page."""

    def __init__(self, issues=(), page_size: int = 100, stale: int = 0):
        super().__init__(default=self._serve)
        self.issues = list(issues)
        self.page_size = page_size
        self.stale = stale
        self.list_answers: list = []
        self.close_answers: list = []
        self.repo_answers: list = []  # what the next ``GET /repos/<inbox>`` (the privacy look) answers instead
        self.private: object = True  # the ``private`` value that look answers with
        self.close_always: object = None  # a Response or an exception every close answers with, once set
        self.next_link: str | None = None
        self.closed: list[int] = []  # the issue numbers closed, in order
        self.close_bodies: list = []
        self._lagging: list[list] = []  # [issue, reads left]: closed, but the list still shows it

    def listing_calls(self) -> list[str]:
        """The reads of the issue list (not the look at the repository)."""
        return [path for method, path, _, _ in self.calls if method == "GET" and "/issues" in path]

    def repo_calls(self) -> list[str]:
        return [path for method, path, _, _ in self.calls if method == "GET" and "/issues" not in path]

    def close_calls(self) -> list[str]:
        return [path for method, path, _, _ in self.calls if method == "PATCH"]

    def _serve(self, method, path, key, body):
        repo = _REPO.fullmatch(path)
        if method == "GET" and repo:  # the privacy look
            if self.repo_answers:
                return self._queued(self.repo_answers)
            return response(200, {"full_name": repo["repo"], "private": self.private})
        if method == "GET" and self.list_answers:  # an answer a test queued, for whatever page is asked
            return self._queued(self.list_answers)
        listed = _LIST.fullmatch(path)
        if method == "GET" and listed:
            return self._page(listed)
        one = _ONE.fullmatch(path)
        if method == "PATCH" and one:
            return self._close(int(one["number"]), body)
        return response(404, _MISSING)

    def _page(self, listed):
        page = int(listed["page"] or 1)
        shown = list(self.issues)
        if page == 1:  # an issue closed a moment ago is still shown for as many reads as ``stale`` says
            for each in self._lagging:
                if each[1] > 0:
                    shown.append(each[0])
                    each[1] -= 1
        start = (page - 1) * self.page_size
        headers = {}
        if start + self.page_size < len(shown):
            headers["link"] = (f'<{self.next_link or self._address(listed["repo"], page + 1)}>; rel="next", '
                               f'<{self._address(listed["repo"], 99)}>; rel="last"')
        return response(200, shown[start:start + self.page_size], headers)

    @staticmethod
    def _queued(queue: list):
        answer = queue.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    @staticmethod
    def _address(repo: str, page: int) -> str:
        return f"{ORIGIN}/repos/{repo}/issues?state=open&per_page=100&page={page}"

    def _close(self, number: int, body):
        if self.close_always is not None:
            if isinstance(self.close_always, BaseException):
                raise self.close_always
            return self.close_always
        if self.close_answers:
            return self._queued(self.close_answers)
        if any(each[0]["number"] == number for each in self._lagging):  # closed already: GitHub answers 200 again
            self.closed.append(number)
            self.close_bodies.append(body)
            return response(200, {"number": number, "state": "closed"})
        found = next((each for each in self.issues if isinstance(each, dict) and each.get("number") == number), None)
        if found is None:
            return response(404, _MISSING)
        self.closed.append(number)
        self.close_bodies.append(body)
        self.issues = [each for each in self.issues if each is not found]
        if self.stale:
            self._lagging.append([dict(found), self.stale])
        return response(200, dict(found, state="closed"))
