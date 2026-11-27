"""Collecting shared links from the phone inbox (Task 14): ``collect`` against a fake GitHub (``fake_inbox.py``), and the
scheduler that runs it on the background thread (``InboxChecks``). Nothing here reaches the internet, and the key is a
value made fresh for each test (the ``canary`` fixture) and held in the per-test Credential Manager entry."""

import sqlite3
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fake_github import response
from fake_inbox import ORIGIN, FakeInbox, issue, make_settings, rate_limited, secondary_limited

from study_transcriber import credential, inbox, net
from study_transcriber.background import Background
from study_transcriber.inbox import Collected, InboxChecks, collect, find_link
from study_transcriber.linestore import LineStore

REPO = "owner/inbox"
LINK = "https://vm.tiktok.com/ZMmadeup1/"
OTHER = "https://www.instagram.com/reel/madeup2/"
THIRD = "https://www.youtube.com/watch?v=madeup3"
LIST_PATH = f"/repos/{REPO}/issues?state=open&per_page=100"


@pytest.fixture
def store(tmp_path):
    found = LineStore(tmp_path / "line.db")
    yield found
    found.close()


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


def urls(store: LineStore) -> list[str]:
    return [item.url for item in store.snapshot().waiting]


def receipts(store: LineStore) -> list[tuple]:
    return sqlite3.connect(store._path).execute("SELECT id, repo, number FROM inbox_receipts ORDER BY id").fetchall()


# ---- the happy path and the exactly-once rules -------------------------------------------------------------------------

def test_open_issues_added_and_closed(store, settings, canary):
    github = FakeInbox([issue(101, 1, f"look {LINK}"), issue(102, 2, "x", f"see {OTHER}")])
    found = collect(store, settings, canary, github)
    assert found == Collected(added=2, closed=2, skipped=(), problem=None)
    assert urls(store) == [LINK, OTHER]
    assert {item.source for item in store.snapshot().waiting} == {"phone"}
    assert {item.topic for item in store.snapshot().waiting} == {""}
    assert receipts(store) == [(101, REPO, 1), (102, REPO, 2)]
    assert github.closed == [1, 2]
    assert github.close_bodies == [{"state": "closed", "state_reason": "completed"}] * 2
    assert github.listing_calls() == [LIST_PATH]
    assert github.issues == []


def test_every_call_carries_the_key_and_goes_to_this_inbox(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    collect(store, settings, canary, github)
    assert {key for _, _, key, _ in github.calls} == {canary}
    assert github.paths() == [f"/repos/{REPO}", LIST_PATH, f"/repos/{REPO}/issues/1"]  # the privacy look, the list, the close


def test_a_second_check_finds_nothing_to_do(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    collect(store, settings, canary, github)
    assert collect(store, settings, canary, github) == Collected(0, 0, (), None)
    assert urls(store) == [LINK]


class Crash(BaseException):
    """The tool dies here: nothing after it runs (a BaseException, so nothing in ``collect`` can catch it)."""


def test_crash_between_add_and_close_neither_lost_nor_doubled(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    github.close_answers.append(Crash())
    with pytest.raises(Crash):
        collect(store, settings, canary, github)
    assert urls(store) == [LINK]  # added, and its receipt is there
    assert receipts(store) == [(101, REPO, 1)]
    assert github.issues != []  # and still open on GitHub
    found = collect(store, settings, canary, github)  # the next check closes it, and adds nothing
    assert found == Collected(added=0, closed=1, skipped=(), problem=None)
    assert urls(store) == [LINK]
    assert github.closed == [1]


@pytest.mark.parametrize("answer, problem, closed_first", [
    (response(500, {"message": "Server Error"}), None, [2]),  # the other one is still closed
    (rate_limited(), "busy", []),  # a rate limit: the rest wait for the next check (and the notice says GitHub is busy)
    (secondary_limited(), "busy", []),
    (response(429, {"message": "slow down"}), "busy", []),
    (response(403, {"message": "Resource not accessible by personal access token"}), "cant_close", [2]),
    (response(401, {"message": "Bad credentials"}), "cant_close", [2]),
    (response(404, {"message": "Not Found"}), "cant_close", [2]),
    (net.NetError("no answer"), None, []),  # no answer at all: closing stops for this check (see the slow-batch test)
])
def test_failed_close_retried_next_check(store, settings, canary, answer, problem, closed_first):
    github = FakeInbox([issue(101, 1, LINK), issue(102, 2, OTHER)])
    github.close_answers.append(answer)
    first = collect(store, settings, canary, github)
    assert first == Collected(added=2, closed=len(closed_first), skipped=(), problem=problem)  # both are in the line
    assert github.closed == closed_first
    second = collect(store, settings, canary, github)  # the next check sees the receipts and only closes
    assert second == Collected(added=0, closed=2 - len(closed_first), skipped=(), problem=None)  # all closes worked
    assert sorted(github.closed) == [1, 2]
    assert urls(store) == [LINK, OTHER]


def test_a_close_that_times_out_stops_the_closing_of_that_check(store, settings, canary):
    """A slow batch (100 shares, a connection that stopped answering after the list) must not hold the one background thread
    for 100 timeouts: the first close with no answer ends the closing; every share is still added and recorded, and the
    next check closes them through their receipts."""
    issues = [issue(1000 + n, n, f"https://example.invalid/v/{n}") for n in range(1, 101)]
    github = FakeInbox(issues)
    github.close_always = net.NetError("The connection to the server failed.")
    found = collect(store, settings, canary, github)
    assert found == Collected(added=100, closed=0, skipped=(), problem=None)
    assert len(github.close_calls()) == 1  # one try, then it gave up for this check
    assert len(receipts(store)) == 100 and len(urls(store)) == 100
    github.close_always = None
    again = collect(store, settings, canary, github)
    assert again == Collected(added=0, closed=100, skipped=(), problem=None)
    assert len(urls(store)) == 100 and len(receipts(store)) == 100


def test_a_key_that_cannot_close_reports_it_and_clears_when_the_closes_work(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK), issue(102, 2, OTHER), issue(103, 3, THIRD)])
    github.close_always = response(403, {"message": "Resource not accessible by personal access token"})
    first = collect(store, settings, canary, github)
    assert first == Collected(added=3, closed=0, skipped=(), problem="cant_close")  # the rest was still collected
    assert len(github.close_calls()) == 3  # and every close was tried (a refusal is quick, unlike no answer)
    github.close_always = None  # the key was given write access
    fixed = collect(store, settings, canary, github)
    assert fixed == Collected(added=0, closed=3, skipped=(), problem=None)


def test_a_bigger_problem_wins_over_cant_close(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    github.close_always = response(403, {"message": "no"})
    assert collect(store, settings, canary, github).problem == "cant_close"
    github.list_answers.append(response(401, None))
    assert collect(store, settings, canary, github) == Collected(0, 0, (), "refused")  # the list stops the check


def test_new_inbox_with_overlapping_numbers_still_collected(store, tmp_path, canary):
    first = FakeInbox([issue(101, 1, LINK)])
    collect(store, make_settings(tmp_path, "owner/one"), canary, first)
    second = FakeInbox([issue(202, 1, OTHER)])  # a new inbox: its issue is number 1 again, with an id of its own
    found = collect(store, make_settings(tmp_path, "owner/two"), canary, second)
    assert found.added == 1
    assert urls(store) == [LINK, OTHER]
    assert receipts(store) == [(101, "owner/one", 1), (202, "owner/two", 1)]


def test_a_renamed_inbox_does_not_add_its_old_issues_again(store, tmp_path, canary):
    old = FakeInbox([issue(101, 1, LINK)])
    old.close_answers.append(response(500, None))  # left open
    collect(store, make_settings(tmp_path, "owner/old"), canary, old)
    renamed = FakeInbox([issue(101, 1, LINK)])  # the same issue (the same global id) under its new name
    found = collect(store, make_settings(tmp_path, "owner/new"), canary, renamed)
    assert found == Collected(added=0, closed=1, skipped=(), problem=None)
    assert urls(store) == [LINK]
    assert renamed.close_calls() == ["/repos/owner/new/issues/1"]


def test_received_issue_not_added_again_after_filed(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    github.close_answers.append(response(500, None))
    collect(store, settings, canary, github)
    item = store.next()
    store.done(item.id)  # filed ...
    store.remove_done()  # ... and gone from the line at the next start
    assert urls(store) == []
    found = collect(store, settings, canary, github)  # the issue is still open: only closed
    assert found == Collected(added=0, closed=1, skipped=(), problem=None)
    assert urls(store) == []
    assert store.snapshot().done == 0


def test_a_removed_link_is_not_added_again_either(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    github.close_answers.append(response(500, None))
    collect(store, settings, canary, github)
    store.remove(store.snapshot().waiting[0].id)
    collect(store, settings, canary, github)
    assert urls(store) == []


def test_just_closed_issue_still_listed_not_added_again(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)], stale=2)  # GitHub's open list lags by seconds: it still shows it
    assert collect(store, settings, canary, github).added == 1
    store.next()  # the link is on its way
    again = collect(store, settings, canary, github)  # the list still shows the closed issue
    assert again.added == 0
    assert again.closed == 1  # only closed again, which GitHub answers 200 for an issue already closed
    assert urls(store) == []
    assert len(receipts(store)) == 1
    assert collect(store, settings, canary, github) == Collected(0, 1, (), None)  # one more lagging read
    assert collect(store, settings, canary, github) == Collected(0, 0, (), None)  # and then the lag is over


def test_a_link_already_in_the_line_still_records_the_receipt(store, settings, canary):
    store.add(LINK, "")
    github = FakeInbox([issue(101, 1, LINK)])
    found = collect(store, settings, canary, github)
    assert found == Collected(added=0, closed=1, skipped=(), problem=None)  # nothing new was added ...
    assert receipts(store) == [(101, REPO, 1)]  # ... and the share is recorded and closed
    assert urls(store) == [LINK]


def test_a_link_that_needs_you_still_records_the_receipt(store, settings, canary):
    store.add(LINK, "")
    item = store.next()
    store.fail(item.id, "download", "no")
    github = FakeInbox([issue(101, 1, LINK)])
    found = collect(store, settings, canary, github)
    assert found.added == 0 and found.closed == 1
    assert receipts(store) == [(101, REPO, 1)]
    assert len(store.snapshot().failed) == 1


def test_the_same_issue_listed_twice_is_added_once(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK), issue(101, 1, LINK)])  # pages can overlap when issues move between reads
    found = collect(store, settings, canary, github)
    assert found.added == 1
    assert urls(store) == [LINK]


def test_a_shared_link_twice_in_two_issues_is_one_link_and_two_receipts(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK), issue(102, 2, LINK)])
    found = collect(store, settings, canary, github)
    assert found == Collected(added=1, closed=2, skipped=(), problem=None)
    assert urls(store) == [LINK]
    assert len(receipts(store)) == 2


def test_a_folder_that_lost_a_note_files_a_new_share_again(store, tmp_path, canary):
    """2026-11-20 amendment: collection never depends on the mode. In a folder there is no deleted list, so a link whose note
    was deleted (its row gone from the line) is added again by a new share; an old issue whose receipt exists is only closed."""
    settings = make_settings(tmp_path, keep_as="folder")
    old = FakeInbox([issue(101, 1, LINK)])
    old.close_answers.append(response(500, None))
    collect(store, settings, canary, old)
    item = store.next()
    store.done(item.id)  # filed; the person deleted the note from the folder, and the line forgot it
    store.remove_done()
    github = FakeInbox([issue(101, 1, LINK), issue(150, 5, f"again {LINK}")])
    found = collect(store, settings, canary, github)
    assert found == Collected(added=1, closed=2, skipped=(), problem=None)  # the new share files again; the old one is only closed
    assert urls(store) == [LINK]
    assert [number for number in github.closed] == [1, 5]
    assert {row[0] for row in receipts(store)} == {101, 150}


def test_inbox_works_in_folder_mode(store, tmp_path, canary):
    settings = make_settings(tmp_path, keep_as="folder")
    github = FakeInbox([issue(101, 1, LINK)])
    assert collect(store, settings, canary, github) == Collected(1, 1, (), None)
    assert urls(store) == [LINK]


# ---- listing: pages, pull requests, the list's own words -------------------------------------------------------------------

def test_pull_requests_skipped(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK, pull=True), issue(102, 2, OTHER)])
    found = collect(store, settings, canary, github)
    assert found == Collected(added=1, closed=1, skipped=(), problem=None)
    assert urls(store) == [OTHER]
    assert github.closed == [2]


def test_pages_followed(store, settings, canary):
    github = FakeInbox([issue(100 + n, n, f"https://example.invalid/{n}") for n in range(1, 6)], page_size=2)
    found = collect(store, settings, canary, github)
    assert found.added == 5 and found.closed == 5
    assert github.listing_calls() == [LIST_PATH, f"{LIST_PATH}&page=2", f"{LIST_PATH}&page=3"]


def test_every_page_is_read_before_any_issue_is_closed(store, settings, canary):
    """Closing an issue moves the later ones up a page; so none is closed until the whole list has been read."""
    github = FakeInbox([issue(100 + n, n, f"https://example.invalid/{n}") for n in range(1, 5)], page_size=2)
    collect(store, settings, canary, github)
    methods = [method for method, *_ in github.calls]
    assert methods == ["GET", "GET", "GET", "PATCH", "PATCH", "PATCH", "PATCH"]  # the privacy look, two pages, four closes


def test_at_most_ten_pages_a_check(store, settings, canary):
    github = FakeInbox([issue(100 + n, n, f"https://example.invalid/{n}") for n in range(1, 13)], page_size=1)
    first = collect(store, settings, canary, github)
    assert first.problem is None
    assert len(github.listing_calls()) == 10
    assert first.added == 10 and first.closed == 10
    second = collect(store, settings, canary, github)  # the next check reads the rest
    assert second.added == 2
    assert len(urls(store)) == 12


@pytest.mark.parametrize("address", [
    "http://api.github.com/repositories/1/issues?page=2",  # not https
    "https://api.github.com.evil.invalid/repositories/1/issues?page=2",  # another host that starts the same way
    "https://api.github.com@evil.invalid/x",  # a user part that makes the host another
    "https://api.github.com:444/repositories/1/issues?page=2",  # another port
    "https://evil.invalid/repositories/1/issues?page=2",
    "//api.github.com/repositories/1/issues?page=2",
    "https://API.github.com/repositories/1/issues?page=2",  # exactly the address, not a look-alike
    "https://api.github.com/../../x",  # a path the tool never asks for
    "https://api.github.com//repositories/1/issues",
    "https://api.github.com/repositories/1/issues?page=2#frag",
    "https://api.github.com/repositories/1/issues?a=<b>",
    "https://api.github.com",  # no path at all
    "",
])
def test_next_page_only_at_the_github_api(store, settings, canary, address):
    github = FakeInbox([issue(100 + n, n, f"https://example.invalid/{n}") for n in range(1, 4)], page_size=2)
    github.next_link = address if address else " "
    found = collect(store, settings, canary, github)
    assert github.listing_calls() == [LIST_PATH]  # the listing ends here: nothing is asked of that address
    assert found.problem is None  # and no problem is shown for it
    assert found.added == 2  # the first page is still collected
    assert all(not path.startswith("http") for path in github.paths())


def test_a_link_header_without_a_next_page_ends_the_listing(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    github.list_answers.append(response(200, [issue(101, 1, LINK)], {"link": '<https://api.github.com/x?page=1>; rel="prev"'}))
    assert collect(store, settings, canary, github).added == 1
    assert len(github.listing_calls()) == 1


def test_a_list_that_is_not_a_list_is_not_trusted(store, settings, canary):
    github = FakeInbox()
    github.list_answers.append(response(200, {"message": "something else"}))
    found = collect(store, settings, canary, github)
    assert found.problem == "busy" and found.added == 0 and github.close_calls() == []


def test_items_that_are_not_issues_are_left_alone(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    github.issues += ["text", 5, None, {"id": "x", "number": 2, "title": LINK}, {"id": 7, "title": LINK},
                      {"id": 8, "number": True, "title": LINK},
                      {"id": 9, "number": 3, "title": 12, "body": 5, "author_association": "OWNER"}]
    found = collect(store, settings, canary, github)
    assert found.added == 1
    assert urls(store) == [LINK]
    assert found.skipped == ((9, 3),)  # an issue with a number and an id and no text there is an item with no link


@pytest.mark.parametrize("answer, problem", [
    (net.NetError("The connection to the server failed."), "offline"),
    (net.NetError("The server's answer was too big."), "offline"),
    (net.NetError(net.REDIRECT_REFUSED, 301), "unreachable"),  # a renamed repository answers with a redirect
    (response(401, {"message": "Bad credentials"}), "refused"),
    (rate_limited(), "busy"),
    (response(429, {"message": "slow down"}), "busy"),
    (response(403, {"message": "Resource not accessible by personal access token"}), "unreachable"),
    (response(403, {"message": "x"}, {"x-ratelimit-remaining": "17"}), "unreachable"),
    (secondary_limited(), "busy"),  # a 403 with a retry-after and quota left is the secondary rate limit
    (response(429, {"message": "slow down"}, {"retry-after": "60"}), "busy"),
    (response(404, {"message": "Not Found"}), "unreachable"),
    (response(410, {"message": "Gone"}), "unreachable"),
    (response(500, None), "busy"),
    (response(502, None), "busy"),
    (response(503, {"message": "x"}), "busy"),
])
def test_401_403_404_5xx_rate_limit_problems(store, settings, canary, answer, problem):
    github = FakeInbox([issue(101, 1, LINK)])
    github.list_answers.append(answer)
    found = collect(store, settings, canary, github)
    assert found == Collected(added=0, closed=0, skipped=(), problem=problem)
    assert urls(store) == [] and receipts(store) == []
    assert github.close_calls() == []  # a problem on the list stops the check: nothing was added or closed


@pytest.mark.parametrize("answer, problem", [
    (net.NetError("The connection to the server failed."), "offline"),
    (net.NetError(net.REDIRECT_REFUSED, 301), "unreachable"),
    (response(401, {"message": "Bad credentials"}), "refused"),
    (rate_limited(), "busy"),
    (response(429, {"message": "slow down"}), "busy"),
    (secondary_limited(), "busy"),
    (response(403, {"message": "Resource not accessible by personal access token"}), "unreachable"),
    (response(404, {"message": "Not Found"}), "unreachable"),
    (response(500, None), "busy"),
    (response(200, {"full_name": REPO}), "busy"),  # an answer that does not say whether it is private is not trusted
    (response(200, {"private": "true"}), "busy"),  # nor one that says it in another shape
    (response(200, [True]), "busy"),
])
def test_the_privacy_look_maps_through_the_same_status_rules(store, settings, canary, answer, problem):
    github = FakeInbox([issue(101, 1, LINK)])
    github.repo_answers.append(answer)
    found = collect(store, settings, canary, github)
    assert found == Collected(0, 0, (), problem)
    assert github.listing_calls() == [] and github.close_calls() == [] and urls(store) == [] and receipts(store) == []


def test_an_inbox_that_turns_public_is_not_collected_from(store, settings, canary):
    """Anyone can open an issue in a public repository: the issues of one are never read, added or closed. And one an outsider
    left there stays untouched when the inbox is private again; a later share by the owner is collected."""
    github = FakeInbox([issue(101, 1, LINK)])
    assert collect(store, settings, canary, github) == Collected(1, 1, (), None)  # private: collected
    github.issues = [issue(102, 2, OTHER, association="NONE")]  # an outsider's, made while it was public
    github.private = False  # made public on GitHub between two checks
    found = collect(store, settings, canary, github)
    assert found == Collected(0, 0, (), "public")
    assert urls(store) == [LINK] and len(receipts(store)) == 1  # nothing added
    assert len(github.listing_calls()) == 1 and github.closed == [1]  # nothing even listed, nothing closed
    github.private = True  # and back: the outsider's issue is still not collected
    assert collect(store, settings, canary, github) == Collected(0, 0, (), None, outsiders=((102, 2),))
    assert urls(store) == [LINK] and github.closed == [1] and len(receipts(store)) == 1
    github.issues.append(issue(103, 3, THIRD))  # a later share, by the owner
    assert collect(store, settings, canary, github) == Collected(1, 1, (), None, outsiders=((102, 2),))
    assert urls(store) == [LINK, THIRD] and github.closed == [1, 3]


@pytest.mark.parametrize("association, collected", [
    ("OWNER", True), ("MEMBER", True), ("COLLABORATOR", True),
    ("NONE", False), ("CONTRIBUTOR", False), ("FIRST_TIME_CONTRIBUTOR", False), ("FIRST_TIMER", False), ("MANNEQUIN", False),
    ("owner", False), ("", False), (None, False), (7, False),
])
def test_only_issues_made_by_the_owner_or_the_inbox_team_are_collected(store, settings, canary, association, collected):
    github = FakeInbox([issue(101, 1, LINK, association=association)])
    found = collect(store, settings, canary, github)
    if collected:
        assert found == Collected(1, 1, (), None) and urls(store) == [LINK] and github.closed == [1]
    else:  # left open, no receipt, no PATCH, and never anything of it but its number
        assert found == Collected(0, 0, (), None, outsiders=((101, 1),))
        assert urls(store) == [] and receipts(store) == [] and github.close_calls() == []


def test_an_issue_with_no_author_information_is_not_collected(store, settings, canary):
    first = issue(101, 1, LINK)
    del first["author_association"]
    found = collect(store, settings, canary, FakeInbox([first]))
    assert found.outsiders == ((101, 1),) and urls(store) == []


def test_outsiders_and_items_with_no_link_are_listed_apart(store, settings, canary):
    hostile = '<b>x</b> https://evil.example/ \\\\host\\share'
    github = FakeInbox([issue(101, 1, hostile, association="NONE"), issue(102, 2, "a thought"),
                        issue(103, 3, LINK), issue(104, 4, "-x", association="CONTRIBUTOR")])
    found = collect(store, settings, canary, github)
    assert found == Collected(1, 1, ((102, 2),), None, outsiders=((101, 1), (104, 4)))
    assert github.closed == [3] and "evil" not in repr(found) and "host" not in repr(found)


def test_one_look_at_the_repository_a_check_and_it_carries_the_key(store, settings, canary):
    github = FakeInbox([])
    collect(store, settings, canary, github)
    collect(store, settings, canary, github)
    assert github.repo_calls() == [f"/repos/{REPO}"] * 2
    assert [call[0] for call in github.calls] == ["GET"] * 4 and {call[2] for call in github.calls} == {canary}


def test_a_problem_on_a_later_page_stops_the_check_before_anything_changes(store, settings, canary):
    github = FakeInbox([issue(100 + n, n, f"https://example.invalid/{n}") for n in range(1, 5)], page_size=2)
    first = response(200, github.issues[:2], {"link": f'<{ORIGIN}/repositories/1/issues?page=2>; rel="next"'})
    github.list_answers += [first, response(500, None)]
    found = collect(store, settings, canary, github)
    assert found.problem == "busy" and found.added == 0 and github.close_calls() == []
    assert urls(store) == []


def test_offline_notice_and_retry(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    github.list_answers.append(net.NetError("The connection to the server failed."))
    assert collect(store, settings, canary, github).problem == "offline"
    assert collect(store, settings, canary, github) == Collected(1, 1, (), None)  # the next check: collected


def test_a_server_error_on_a_close_is_not_a_problem_of_the_check(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    github.close_answers.append(response(502, None))
    assert collect(store, settings, canary, github).problem is None


@pytest.mark.parametrize("limited", [rate_limited(), secondary_limited(), response(429, {"message": "slow"}, {"retry-after": "30"})])
def test_a_rate_limit_on_a_close_is_busy_stops_the_closing_and_is_never_a_key_problem(store, settings, canary, limited):
    """The secondary limit is a 403 with a ``retry-after`` and quota left: it is GitHub being busy, not the key lacking
    permission. The rest of the closes wait for the next check (their receipts are there), and the notice is "busy"."""
    github = FakeInbox([issue(101, 1, LINK), issue(102, 2, OTHER), issue(103, 3, THIRD)])
    github.close_always = limited
    found = collect(store, settings, canary, github)
    assert found == Collected(added=3, closed=0, skipped=(), problem="busy")  # still collected
    assert len(github.close_calls()) == 1  # and no more writes while limited
    github.close_always = None
    assert collect(store, settings, canary, github) == Collected(added=0, closed=3, skipped=(), problem=None)


def test_a_rate_limit_after_a_refusal_is_still_busy(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK), issue(102, 2, OTHER)])
    github.close_answers += [response(403, {"message": "no"}), secondary_limited()]
    assert collect(store, settings, canary, github).problem == "busy"  # the bigger problem of the two


def test_a_key_that_is_not_the_shape_of_a_key_is_refused_without_a_call(store, settings):
    github = FakeInbox([issue(101, 1, LINK)])
    found = collect(store, settings, "has a space", github)
    assert found == Collected(0, 0, (), "refused")
    assert github.calls == []


def test_no_inbox_no_call(store, tmp_path, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    assert collect(store, make_settings(tmp_path, ""), canary, github) == Collected(0, 0, (), None)
    assert github.calls == []


# ---- the link in an item ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title, body, expected", [
    ("Check out this video! https://vm.tiktok.com/ZMmadeup1/ #fyp", None, "https://vm.tiktok.com/ZMmadeup1/"),
    ("Look at this (https://example.invalid/a)", None, None),  # a run starts with the scheme: this one starts with "("
    ("see https://example.invalid/a).", None, "https://example.invalid/a"),
    ("see https://example.invalid/a>", None, "https://example.invalid/a"),
    ("see https://example.invalid/a],", None, "https://example.invalid/a"),
    ("see https://example.invalid/a;!?\"'", None, "https://example.invalid/a"),
    ("see https://example.invalid/a_(b)", None, "https://example.invalid/a_(b)"),  # a balanced bracket is part of the link
    ("see https://example.invalid/a_(b).", None, "https://example.invalid/a_(b)"),
    ("see https://example.invalid/a_(b))", None, "https://example.invalid/a_(b)"),  # more closing than opening: one goes
    ("(see https://x.com/a)", None, "https://x.com/a"),  # the closing one belongs to the sentence
    ("https://example.invalid/a)", None, "https://example.invalid/a"),
    ("https://example.invalid/[x]", None, "https://example.invalid/[x]"),
    ("https://example.invalid/a]", None, "https://example.invalid/a"),
    ("https://example.invalid/a[b]]", None, "https://example.invalid/a[b]"),
    ("no link here", "text https://example.invalid/b more", "https://example.invalid/b"),
    ("title https://example.invalid/t", "body https://example.invalid/b", "https://example.invalid/t"),  # the title first
    ("", "line one\nline two\thttps://example.invalid/b", "https://example.invalid/b"),
    ("HTTPS://EXAMPLE.INVALID/UP", "", "HTTPS://EXAMPLE.INVALID/UP"),
    ("http://a b", "", None),  # "http://a" would be a different address from the one meant: no link at all
    ("http://a", "", None),  # a host with no dot
    ("https://localhost/x", "", None),
    ("https://user@example.invalid/x", "", None),  # user information
    ("https://user:pw@example.invalid/", "", None),
    ("https://example..invalid/x", "", None),
    ("https://.example.invalid/x", "", None),
    ("https://example.invalid:99999/x", "", None),  # a port that is not one
    ("https://[::1]/x", "", None),
    ("https://example.invalid:8080/x", "", "https://example.invalid:8080/x"),
    ("-x", "", None),
    ("--exec=calc", "", None),
    ("-https://example.invalid/a", "", None),
    ("file:///c:/secret.txt javascript:alert(1)", "", None),
    ("ftp://example.invalid/a", "", None),
    ("https://", "", None),
    ("http://exämple.invalid/a", "", None),  # not printable ASCII
    ("https://example.invalid/a\u00a0b", "", "https://example.invalid/a"),  # a no-break space is whitespace too
    ("x" + "https://example.invalid/", "", None),  # not at the start of a run
    ("https://example.invalid/" + "a" * 2030, "", None),  # longer than 2048
    ("bad https://exämple.invalid/a", "ok https://example.invalid/b", "https://example.invalid/b"),  # title fails, body used
    (None, None, None),
    (12, ["list"], None),
])
def test_first_link_from_tiktok_style_text(title, body, expected):
    assert find_link(title, body) == expected


def test_body_read_is_capped(tmp_path):
    cap = inbox.BODY_LIMIT
    assert cap == 64 * 1024
    assert find_link("", " " * cap + LINK) is None  # a link past the first 64 KB is not read
    assert find_link("", " " * (cap - len(LINK) - 1) + LINK) == LINK  # one that fits is
    assert find_link("", " " * (cap - 10) + LINK) is None  # one the cap cuts is never taken, whole or part


def test_a_long_run_is_cut_before_any_trimming_and_trimming_is_one_pass(monkeypatch):
    """A body of punctuation up to the 64 KB read limit must not cost more than a pass over a link's longest length."""
    seen = []
    real = inbox._trimmed
    monkeypatch.setattr(inbox, "_trimmed", lambda run: seen.append(len(run)) or real(run))
    near = "https://example.com/" + ".)" * 1014  # 2,048 characters of punctuation after a host
    assert find_link("", near) == "https://example.com/"
    huge = "https://example.com/" + ".)" * 32000  # a 64 KB body that is one run
    began = time.perf_counter()
    assert find_link("", huge) is None  # longer than a link can be: no link, and nothing was trimmed
    many = " ".join([near] * 30)  # several near-limit runs in one body
    assert find_link("", many) == "https://example.com/"
    assert time.perf_counter() - began < 0.5
    assert seen and max(seen) <= 2049  # no token longer than a link (plus one) ever reached the trimming
    assert real("https://example.com/a" + ")" * 3000 + "." * 3000) == "https://example.com/a"  # one pass is still right
    assert real("https://example.com/(a" + ")" * 2) == "https://example.com/(a)"


def test_find_link_and_the_link_header_stay_fast_and_only_ever_give_a_valid_link():
    """Fuzz: many hostile texts and headers (long runs, repeated schemes, white space of every kind, near-misses of the
    patterns, up to the 64 KB the body is read to). Whatever comes out is a link the line accepts (no white space, not
    starting with a dash, http or https, at most 2048), and the slowest case stays far inside a second."""
    import random
    from urllib.parse import urlsplit

    from study_transcriber.linkline import valid_link

    rng = random.Random(14)
    pieces = ["http://", "https://", "HTTPS://", "https:/", "http:", "-", "--", " ", "\t", "\n", " ", " ", ")", "]", "<",
              ">", ".", ",", ";", "!", "?", '"', "'", "a", "b", "é", "%20", "/", "#", "example.com/p", "x.io", "\x00", "‮", "x" * 50, "=" * 70]
    slowest = 0.0
    found = 0
    for case in range(600):
        size = rng.choice([1, 5, 40, 400, 4000, 30000])
        text = "".join(rng.choice(pieces) for _ in range(size))[: inbox.BODY_LIMIT + rng.choice([0, 1, 5000])]
        other = "".join(rng.choice(pieces) for _ in range(rng.choice([1, 20, 300])))
        began = time.perf_counter()
        link = find_link(text, other)
        header_cut = "".join(rng.choice(['<', '>', ';', ',', ' ', 'rel=', '"', 'next', 'https://api.github.com/', 'a'])
                             for _ in range(rng.choice([5, 200, 3000, 9000])))
        inbox._next_path(header_cut)
        slowest = max(slowest, time.perf_counter() - began)
        if link is not None:
            found += 1
            assert valid_link(link) and not link.startswith("-") and not any(c.isspace() for c in link)
            parts = urlsplit(link)
            assert parts.scheme in ("http", "https") and "." in parts.hostname and "@" not in parts.netloc
            assert link[:7].lower() == "http://" or link[:8].lower() == "https://"
    assert found > 20  # the check looked at links: it did not pass on none
    assert slowest < 0.5


def test_non_link_item_listed_once_left_open(store, settings, canary):
    github = FakeInbox([issue(101, 1, "just a thought", "no link"), issue(102, 2, LINK)])
    first = collect(store, settings, canary, github)
    assert first == Collected(added=1, closed=1, skipped=((101, 1),), problem=None)
    assert github.closed == [2]  # the item with no link stays open on GitHub
    assert receipts(store) == [(102, REPO, 2)]  # and has no receipt
    again = collect(store, settings, canary, github)  # each check lists it again (the window shows it once a session)
    assert again.skipped == ((101, 1),)


def test_link_with_option_shape_refused(store, settings, canary):
    """``-x`` and ``http://a b`` (the plan's two): each issue stays open and has no queued link, no receipt and no close, so
    editing the issue to a right address is still collected afterwards."""
    github = FakeInbox([issue(101, 1, "-x"), issue(102, 2, "http://a b"), issue(103, 3, "--exec=calc", "-h")])
    found = collect(store, settings, canary, github)
    assert found == Collected(added=0, closed=0, skipped=((101, 1), (102, 2), (103, 3)), problem=None)
    assert urls(store) == [] and receipts(store) == [] and github.close_calls() == []
    github.issues[1]["title"] = "http://a.example.invalid/ b"  # the person corrects it on GitHub
    fixed = collect(store, settings, canary, github)
    assert fixed.added == 1 and urls(store) == ["http://a.example.invalid/"] and github.closed == [2]


def test_a_link_that_ends_in_a_balanced_bracket_is_queued_whole(store, settings, canary):
    github = FakeInbox([issue(101, 1, "https://en.wikipedia.org/wiki/Python_(programming_language)"),
                        issue(102, 2, "(see https://example.invalid/post)")])
    collect(store, settings, canary, github)
    assert urls(store) == ["https://en.wikipedia.org/wiki/Python_(programming_language)", "https://example.invalid/post"]


def test_a_received_issue_is_closed_even_if_its_text_changed(store, settings, canary):
    github = FakeInbox([issue(101, 1, LINK)])
    github.close_answers.append(response(500, None))
    collect(store, settings, canary, github)
    github.issues = [issue(101, 1, "edited into nothing", "")]
    found = collect(store, settings, canary, github)
    assert found == Collected(added=0, closed=1, skipped=(), problem=None)


def test_stranger_text_is_in_no_result(store, settings, canary):
    hostile = '<b>x</b><img src="\\\\host\\share\\p.png"> not a link'
    github = FakeInbox([issue(101, 1, hostile, hostile)])
    found = collect(store, settings, canary, github)
    assert found.skipped == ((101, 1),)  # the number and the id: never the words
    assert "host" not in repr(found) and "<b>" not in repr(found)


def test_the_key_is_in_no_result_and_no_error(store, settings, canary):
    for answer in (net.NetError("The connection to the server failed."), response(401, {"message": "Bad credentials"}),
                   rate_limited(), response(500, None)):
        github = FakeInbox([issue(101, 1, LINK)])
        github.list_answers.append(answer)
        found = collect(store, settings, canary, github)
        assert canary not in repr(found)
    ok = collect(store, settings, canary, FakeInbox([issue(101, 1, LINK)]))
    assert canary not in repr(ok)


# ---- the scheduler -------------------------------------------------------------------------------------------------------

@pytest.fixture
def bg():
    thread = Background()
    yield thread
    thread.stop()


class Seen:
    """A ``collect`` stand-in: records what it was given and the thread it ran on, and can be held."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.threads: list[int] = []
        self.release = threading.Event()
        self.release.set()
        self.entered = threading.Event()
        self.answer = Collected(0, 0, (), None)

    def __call__(self, store, settings, key, github=None):
        self.calls.append((settings.inbox_repo, key))
        self.threads.append(threading.get_ident())
        self.entered.set()
        assert self.release.wait(10)
        return self.answer


def wait_done(checks: InboxChecks, at: float = 0.0, timeout: float = 5.0):
    """Poll until a result is in; the outcome."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        outcome = checks.poll(at)
        if outcome is not None:
            return outcome
        time.sleep(0.005)
    raise AssertionError("no check finished")


@pytest.fixture
def seen():
    return Seen()


@pytest.fixture
def checks_for(store, bg, seen, canary):
    def build(settings_now, with_key=True, **options):
        if with_key:
            credential.save(canary)  # the per-test entry: never the real one
        options.setdefault("submit", bg.submit)
        options.setdefault("collect", seen)
        return InboxChecks(store, settings_now, **options)
    return build


def test_the_first_poll_starts_a_check_and_it_runs_off_this_thread(checks_for, settings, seen, canary):
    checks = checks_for(lambda: settings)
    assert checks.poll(0.0) is None  # started
    outcome = wait_done(checks)
    assert outcome.route and outcome.key and outcome.inbox == REPO and outcome.collected == seen.answer
    assert seen.calls == [(REPO, canary)]
    assert seen.threads != [threading.get_ident()]


def test_a_check_every_five_minutes(checks_for, settings, seen):
    checks = checks_for(lambda: settings)
    checks.poll(1000.0)
    wait_done(checks, 1000.0)
    assert checks.poll(1000.0 + 299.0) is None
    assert len(seen.calls) == 1
    checks.poll(1000.0 + 300.0)  # five minutes after the last one began or ended
    wait_done(checks, 1300.0)
    assert len(seen.calls) == 2


def test_the_seconds_until_the_next_check_are_the_schedule_the_pages_count_down_from(checks_for, settings, seen):
    checks = checks_for(lambda: settings)
    assert checks.seconds_until_check(0.0) == 0.0  # the first check is due at the first poll
    checks.poll(1000.0)
    assert checks.seconds_until_check(1000.0) is None  # one is out: no countdown
    wait_done(checks, 1000.0)
    assert checks.seconds_until_check(1000.0) == 300.0
    assert checks.seconds_until_check(1100.5) == 199.5
    assert checks.seconds_until_check(1300.0) == 0.0 and checks.seconds_until_check(5000.0) == 0.0  # due, never negative
    checks.trigger()
    assert checks.seconds_until_check(1100.0) == 0.0  # asked for: the next poll starts it
    checks.poll(1100.0)
    wait_done(checks, 1100.0)
    assert checks.seconds_until_check(1100.0) == 300.0 and len(seen.calls) == 2


def test_never_two_at_a_time_and_one_pending(checks_for, settings, seen):
    seen.release.clear()
    checks = checks_for(lambda: settings)
    checks.poll(0.0)
    assert seen.entered.wait(5)
    for _ in range(5):
        checks.trigger()  # five requests while one is out
        assert checks.poll(1.0) is None
    assert len(seen.calls) == 1 and checks.busy()
    seen.release.set()
    wait_done(checks)  # the first finishes; the pending one starts right after it
    for _ in range(200):
        if len(seen.calls) == 2:
            break
        time.sleep(0.01)
    assert len(seen.calls) == 2
    wait_done(checks)
    assert checks.poll(1.0) is None and len(seen.calls) == 2  # five requests made one check, not five


def test_a_trigger_runs_a_check_at_once(checks_for, settings, seen):
    checks = checks_for(lambda: settings)
    checks.poll(0.0)
    wait_done(checks)
    checks.trigger()
    checks.poll(5.0)  # long before the five minutes are up
    wait_done(checks, 5.0)
    assert len(seen.calls) == 2


def test_no_key_no_checks(checks_for, settings, store):
    """No key stored: nothing is asked of GitHub, there is no problem to show, and the outcome says there is no key."""
    github = FakeInbox([issue(101, 1, LINK)])
    checks = checks_for(lambda: settings, with_key=False, collect=collect, github=github)  # the real collect
    checks.poll(0.0)
    outcome = wait_done(checks)
    assert outcome.route and not outcome.key and outcome.collected is None
    assert github.calls == []
    assert urls(store) == []


def test_a_credential_that_cannot_be_read_is_no_key(checks_for, settings, seen):
    def broken():
        raise credential.CredentialError(credential.READ_FAILED)
    checks = checks_for(lambda: settings, load_key=broken)
    checks.poll(0.0)
    outcome = wait_done(checks)
    assert outcome.route and not outcome.key and outcome.collected is None
    assert seen.calls == []


@pytest.mark.parametrize("settings_now", [lambda: None, lambda: make_settings(Path("."), "")])
def test_no_inbox_set_no_check(checks_for, seen, settings_now):
    checks = checks_for(settings_now)
    outcome = checks.poll(0.0)  # nothing is queued: the answer is at once
    assert outcome is not None and not outcome.route and not outcome.key
    assert not checks.busy() and seen.calls == []


def test_the_inbox_is_read_at_the_start_of_each_check(checks_for, tmp_path, seen):
    now = {"settings": make_settings(tmp_path, "owner/one")}
    checks = checks_for(lambda: now["settings"])
    checks.poll(0.0)
    wait_done(checks)
    now["settings"] = make_settings(tmp_path, "owner/two")
    checks.poll(400.0)
    wait_done(checks, 400.0)
    now["settings"] = replace(now["settings"], inbox_repo="")
    outcome = checks.poll(800.0)
    assert outcome is not None and not outcome.route
    assert [call[0] for call in seen.calls] == ["owner/one", "owner/two"]


def test_the_key_is_read_inside_the_job_once_a_check(checks_for, settings, seen, canary):
    loads: list[int] = []

    def load():
        loads.append(threading.get_ident())
        return canary
    checks = checks_for(lambda: settings, load_key=load)
    assert loads == []  # not at construction
    checks.poll(0.0)
    wait_done(checks)
    assert len(loads) == 1 and loads[0] != threading.get_ident()  # on the background thread, never on this one


def test_a_job_that_fails_does_not_stop_the_checks(checks_for, settings, seen):
    broken = [True]

    def flaky(*args, **kwargs):
        if broken[0]:
            raise sqlite3.OperationalError("disk I/O error")
        return seen(*args, **kwargs)
    checks = checks_for(lambda: settings, collect=flaky)
    checks.poll(0.0)
    for _ in range(1000):  # no outcome comes of it, and no exception reaches the caller
        assert checks.poll(0.0) is None
        if not checks.busy():
            break
        time.sleep(0.005)
    assert not checks.busy()
    broken[0] = False
    checks.poll(400.0)
    assert wait_done(checks, 400.0).collected == seen.answer


def test_the_scheduler_holds_no_key_after_a_check(checks_for, settings, seen, canary):
    checks = checks_for(lambda: settings)
    checks.poll(0.0)
    outcome = wait_done(checks)
    assert canary not in repr(outcome) and canary not in repr(vars(checks))


def test_collect_default_is_the_real_one_and_the_real_call():
    assert InboxChecks.__init__.__kwdefaults__["collect"] is collect
    assert InboxChecks.__init__.__kwdefaults__["github"] is net.github
