"""The deleted list (``deleted.json``), the refusal of a deleted video, the list's change going out with the batch, and
the notes a person deleted or changed by hand. Temp git repos, the fake yt-dlp and engine, and the real note check;
nothing reaches a real repo or the network."""

import hashlib
import json
import os
import random
import subprocess
import sys
import threading
import time
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from transcript_shelf import commit, deleted, worker
from transcript_shelf.commit import HandChanges, flush_outbox, hand_changes
from transcript_shelf.deleted import Deleted, DeletedList, find_deleted, read_deleted, take_off
from transcript_shelf.line import FiledNote
from transcript_shelf.linestore import LineStore
from transcript_shelf.proc import Result, run
from transcript_shelf.progress import ProgressBox, Reply, finished_reporter
from transcript_shelf.repo import MARKER
from transcript_shelf.settings import Settings
from transcript_shelf.startup import Tools
from transcript_shelf.worker import Context, Outcome, process, work_one, worker_loop

FAKES = Path(__file__).parent / "fakes"
TODAY = date(2026, 11, 19)
LINK = "https://www.youtube.com/watch?v=abc123"
NOTE = "youtube/2026-11-19-a-talk-abc123.md"
OTHER_NOTE = "tiktok/2026-11-02-another-77.md"
ENTRY = {"platform": "youtube", "video_id": "abc123", "title": "How to tie a bowline knot",
         "deleted_on": "2026-11-03"}
TWEET_NO_VIDEO = "ERROR: [twitter] 1234567890: No video could be found in this tweet"
SID = "1234567890"
X_LINK = f"https://x.com/pennyfield/status/{SID}"
EMBED = {"html": '<blockquote class="twitter-tweet"><p lang="en" dir="ltr">a short post</p>'
                 f'&mdash; pennyfield (@pennyfield) <a href="{X_LINK}">June 9, 2031</a></blockquote>',
         "author_name": "pennyfield", "url": X_LINK}


def git(repo, *args, check=True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=check)


@pytest.fixture
def home(tmp_path):
    path = tmp_path / "home"
    path.mkdir()
    return path


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "transcripts"
    path.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True, capture_output=True)
    for name, value in (("user.name", "Test"), ("user.email", "test@example.invalid"),
                        ("commit.gpgsign", "false"), ("core.autocrlf", "false"),
                        ("core.hooksPath", str(path.parent / "no-hooks"))):
        git(path, "config", name, value)
    (path / MARKER).write_bytes(b"")
    git(path, "add", "--", MARKER)
    git(path, "commit", "-q", "-m", "first")
    return path


@pytest.fixture
def settings(tmp_path, home, repo):
    return Settings(transcripts=repo, transcripts_remote="", engine=tmp_path / "engine",
                    ytdlp=tmp_path / "yt-dlp.exe", word_list="Claude Code.", home=home)


@pytest.fixture
def tools(tmp_path):
    return Tools(ytdlp=[sys.executable, str(FAKES / "fake_ytdlp.py")],
                 engine=[sys.executable, str(FAKES / "fake_engine.py")], engine_dir=tmp_path,
                 ffprobe=[sys.executable, str(FAKES / "fake_ffprobe.py")])


@pytest.fixture
def line(home):
    store = LineStore(home / "line.db")
    yield store
    store.close()


@pytest.fixture
def seen():
    """What the worker handed the window: the hand changes and the deleted list's problem, in order."""
    return SimpleSeen()


class SimpleSeen:
    def __init__(self) -> None:
        self.hand: list[HandChanges] = []
        self.problems: list[str | None] = []
        self.said: list[str] = []


@pytest.fixture
def ctx(settings, tools, line, seen):
    return Context(settings, tools, line, lambda: TODAY, lambda step, seconds: None, say=seen.said.append,
                   on_hand_changes=seen.hand.append, on_deleted_list=seen.problems.append)


@pytest.fixture
def ytdlp_calls(tmp_path, monkeypatch):
    log = tmp_path / "ytdlp.log"
    monkeypatch.setenv("FAKE_YTDLP_LOG", str(log))
    return lambda: [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.fixture
def engine_calls(tmp_path, monkeypatch):
    log = tmp_path / "engine.log"
    monkeypatch.setenv("FAKE_ENGINE_RECORD", str(log))
    return lambda: [json.loads(row) for row in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.fixture
def no_video(monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_MODE", "fail")
    monkeypatch.setenv("FAKE_YTDLP_STDERR", TWEET_NO_VIDEO)


def write_list(repo: Path, entries) -> Path:
    path = repo / "deleted.json"
    path.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8", newline="\n")
    return path


def sha_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def start(line, url=LINK, topic="", again=False):
    line.add(url, topic, again=again)
    return line.next()


def downloads(calls) -> list:
    return [c for c in calls if "-x" in c]


def committed_in_head(repo) -> list[str]:
    return git(repo, "show", "--name-only", "--format=", "HEAD").stdout.split()


def commit_all(repo, message="a session commit") -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def file_committed_note(repo, rel=NOTE, text="---\ntitle: \"A talk\"\n---\nBody\n") -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    commit_all(repo, f"add {rel}")
    return path


def run_worker(ctx, finished=lambda outcome: None):
    stop = threading.Event()
    thread = threading.Thread(target=worker_loop, args=(ctx, finished), kwargs={"stop": stop}, daemon=True)
    thread.start()

    def finish():
        stop.set()
        thread.join(15)
        assert not thread.is_alive()

    return finish


def wait_for(condition, seconds=30):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


# -- reading the list --------------------------------------------------------------------------------------------


def test_missing_list_is_empty(repo):
    assert not (repo / "deleted.json").exists()
    assert read_deleted(repo) == DeletedList((), None)
    assert find_deleted(repo, "youtube", "abc123") is None


def test_an_empty_list_is_empty_and_fine(repo):
    write_list(repo, [])
    assert read_deleted(repo) == DeletedList((), None)


def test_a_list_is_read_with_its_dates(repo):
    write_list(repo, [ENTRY, {"platform": "tiktok", "video_id": "77", "title": "Another", "deleted_on": "2025-01-31"}])
    found = read_deleted(repo)
    assert found.problem is None
    assert found.entries == (Deleted("youtube", "abc123", "How to tie a bowline knot", date(2026, 11, 3)),
                             Deleted("tiktok", "77", "Another", date(2025, 1, 31)))


def test_find_deleted_matches_the_site_and_the_exact_id(repo):
    write_list(repo, [ENTRY])
    assert find_deleted(repo, "youtube", "abc123") == Deleted("youtube", "abc123", "How to tie a bowline knot",
                                                              date(2026, 11, 3))
    assert find_deleted(repo, "tiktok", "abc123") is None  # the same id on another site is another video
    assert find_deleted(repo, "youtube", "abc124") is None
    assert find_deleted(repo, "youtube", "ABC123") is None


def test_a_video_with_no_known_id_never_matches(repo):
    write_list(repo, [{"platform": "other", "video_id": "(unknown)", "title": "t", "deleted_on": "2026-11-03"}])
    for unknown in ("", "(unknown)", "  "):
        assert find_deleted(repo, "other", unknown) is None


def test_extra_fields_in_an_entry_are_allowed(repo):
    write_list(repo, [{**ENTRY, "reason": "wrong video"}])
    assert read_deleted(repo).problem is None


BAD_LISTS = {
    "not json": b"this is not json",
    "empty file": b"",
    "an object": b'{"platform": "youtube"}',
    "a string": b'"deleted"',
    "an item that is not an object": b'["abc"]',
    "no platform": json.dumps([{k: v for k, v in ENTRY.items() if k != "platform"}]).encode(),
    "no video_id": json.dumps([{k: v for k, v in ENTRY.items() if k != "video_id"}]).encode(),
    "no title": json.dumps([{k: v for k, v in ENTRY.items() if k != "title"}]).encode(),
    "no date": json.dumps([{k: v for k, v in ENTRY.items() if k != "deleted_on"}]).encode(),
    "a number for the id": json.dumps([{**ENTRY, "video_id": 123}]).encode(),
    "null title": json.dumps([{**ENTRY, "title": None}]).encode(),
    "a date that is not ISO": json.dumps([{**ENTRY, "deleted_on": "3 Nov 2026"}]).encode(),
    "a date with no dashes": json.dumps([{**ENTRY, "deleted_on": "20261103"}]).encode(),
    "a date that cannot exist": json.dumps([{**ENTRY, "deleted_on": "2026-02-30"}]).encode(),
    "a date with a time": json.dumps([{**ENTRY, "deleted_on": "2026-11-03T10:00:00"}]).encode(),
    "one good and one bad": json.dumps([ENTRY, {"platform": "x"}]).encode(),
    "bytes that are not UTF-8": b'[{"platform": "\xff"}]',
    "too deep": b"[" * 5000 + b"]" * 5000,
}


@pytest.mark.parametrize("content", BAD_LISTS.values(), ids=BAD_LISTS.keys())
def test_a_list_that_is_not_the_agreed_shape_gives_no_entries_and_a_problem(repo, content):
    (repo / "deleted.json").write_bytes(content)
    found = read_deleted(repo)
    assert found.entries == () and found.problem
    assert find_deleted(repo, "youtube", "abc123") is None  # an unreadable list refuses nothing


def test_the_problem_never_holds_the_files_own_text(repo):
    (repo / "deleted.json").write_text('["SECRET-WORDS-IN-THE-FILE"]', encoding="utf-8")
    assert "SECRET-WORDS" not in (read_deleted(repo).problem or "")


def test_a_list_over_the_size_cap_is_a_problem_and_just_under_it_is_read(repo):
    path = repo / "deleted.json"
    one = json.dumps(ENTRY)
    count = deleted.MAX_BYTES // (len(one) + 2)
    text = "[" + ",".join([one] * count) + "]"
    assert len(text.encode()) <= deleted.MAX_BYTES
    path.write_text(text, encoding="utf-8")
    found = read_deleted(repo)
    assert found.problem is None and len(found.entries) == count
    path.write_text(text + " " * (deleted.MAX_BYTES - len(text) + 1), encoding="utf-8")
    assert path.stat().st_size == deleted.MAX_BYTES + 1
    assert read_deleted(repo).problem


def test_a_folder_named_like_the_list_is_a_problem_not_a_crash(repo):
    (repo / "deleted.json").mkdir()
    found = read_deleted(repo)
    assert found.entries == () and found.problem


def test_a_list_that_is_a_link_is_never_followed(repo, tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps([ENTRY]), encoding="utf-8")
    link = repo / "deleted.json"
    try:
        os.symlink(outside, link)
    except OSError:
        pytest.skip("this account may not make symbolic links")
    found = read_deleted(repo)
    assert found.entries == () and found.problem
    assert find_deleted(repo, "youtube", "abc123") is None
    assert take_off(repo, "youtube", "abc123") is None
    assert json.loads(outside.read_text(encoding="utf-8")) == [ENTRY]  # nothing was written through the link


def test_a_list_that_is_a_link_is_refused_without_reading_it_even_where_no_link_can_be_made(repo, monkeypatch):
    """The same guard as above, driven by the link test the code asks (for an account that may not make symbolic links)."""
    path = write_list(repo, [ENTRY])
    asked = []
    real_islink = os.path.islink
    monkeypatch.setattr(os.path, "islink", lambda p: asked.append(str(p)) or (Path(p) == path) or real_islink(p))
    opened = []
    real_open = Path.open
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: opened.append(self) or real_open(self, *a, **k))
    found = read_deleted(repo)
    assert found.entries == () and found.problem and str(path) in asked
    assert path not in opened  # refused before its bytes were looked at
    assert take_off(repo, "youtube", "abc123") is None
    assert json.loads(path.read_text(encoding="utf-8")) == [ENTRY]


def test_a_list_that_resolves_outside_the_repo_is_refused_without_reading_it(repo, monkeypatch):
    path = write_list(repo, [ENTRY])
    monkeypatch.setattr(deleted, "inside", lambda r, rel: None)
    opened = []
    real_open = Path.open
    monkeypatch.setattr(Path, "open", lambda self, *a, **k: opened.append(self) or real_open(self, *a, **k))
    found = read_deleted(repo)
    assert found.entries == () and found.problem and path not in opened


def test_a_repo_reached_through_a_junction_still_reads_its_own_list(repo, tmp_path):
    write_list(repo, [ENTRY])
    junction = tmp_path / "via"
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(repo)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("no junction could be made")
    assert read_deleted(junction).problem is None


def test_reading_never_raises_on_random_bytes_and_is_quick(repo):
    rng = random.Random(7)
    seeds = [json.dumps([ENTRY]).encode(), json.dumps([ENTRY] * 20).encode(), b'[{"platform":"a"}]']
    slowest = slowest_wall = 0.0
    for _ in range(400):
        data = bytearray(rng.choice(seeds))
        for _ in range(rng.randint(1, 6)):
            data[rng.randrange(len(data))] = rng.randrange(256)
        (repo / "deleted.json").write_bytes(bytes(data))
        # This thread's own processor time: what the reading costs, not a virus scan of the file or other programs
        # taking the processor (a wall clock read 0.54 s once in a busy full run). The wall clock gets a wide limit of its
        # own, for a read that waits on something (a lock, the disk) and so costs no processor time.
        began, began_wall = time.thread_time(), time.perf_counter()
        found = read_deleted(repo)
        slowest = max(slowest, time.thread_time() - began)
        slowest_wall = max(slowest_wall, time.perf_counter() - began_wall)
        assert isinstance(found, DeletedList) and (found.problem is None) == (found.entries != () or data.strip() == b"[]")
    assert slowest < 0.5 and slowest_wall < 5


# -- taking an entry off --------------------------------------------------------------------------------------


OTHERS = [{"platform": "tiktok", "video_id": "77", "title": "Another", "deleted_on": "2025-01-31", "note": "kept"},
          {"platform": "youtube", "video_id": "zzz", "title": "Third", "deleted_on": "2026-02-02"}]


def test_take_off_removes_only_that_entry_keeps_the_others_in_order_and_returns_the_hash(repo):
    path = write_list(repo, [OTHERS[0], ENTRY, OTHERS[1]])
    sha = take_off(repo, "youtube", "abc123")
    assert sha == sha_of(path)
    assert json.loads(path.read_text(encoding="utf-8")) == OTHERS  # order kept, extra fields kept
    raw = path.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n") and not raw.endswith(b"\n\n")
    assert find_deleted(repo, "youtube", "abc123") is None and find_deleted(repo, "youtube", "zzz") is not None
    assert sorted(p.name for p in repo.iterdir() if p.name != ".git") == [MARKER, "deleted.json"]  # no temp file left


def test_take_off_the_last_entry_leaves_an_empty_list(repo):
    path = write_list(repo, [ENTRY])
    assert take_off(repo, "youtube", "abc123") == sha_of(path)
    assert json.loads(path.read_text(encoding="utf-8")) == []


def test_take_off_rewrites_a_list_written_with_windows_line_ends_with_unix_ones(repo):
    path = repo / "deleted.json"
    path.write_bytes(json.dumps([ENTRY, OTHERS[1]], indent=2).replace("\n", "\r\n").encode())
    assert take_off(repo, "youtube", "abc123") == sha_of(path)
    assert b"\r" not in path.read_bytes()


def test_take_off_does_nothing_when_it_was_not_on_the_list(repo):
    path = write_list(repo, OTHERS)
    before = path.read_bytes()
    assert take_off(repo, "youtube", "abc123") is None
    assert take_off(repo, "tiktok", "abc123") is None
    assert path.read_bytes() == before


def test_take_off_does_nothing_for_a_missing_list(repo):
    assert take_off(repo, "youtube", "abc123") is None
    assert not (repo / "deleted.json").exists()


def test_take_off_never_rewrites_a_list_it_cannot_read(repo):
    path = repo / "deleted.json"
    path.write_bytes(b'[{"platform": "youtube", "video_id": "abc123"}]')  # no title, no date: a problem list
    before = path.read_bytes()
    assert take_off(repo, "youtube", "abc123") is None
    assert path.read_bytes() == before


def test_take_off_replaces_the_whole_file_in_one_step(repo, monkeypatch):
    path = write_list(repo, [ENTRY, OTHERS[1]])
    replaced = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: replaced.append((Path(a).name, Path(b).name)) or real(a, b))
    take_off(repo, "youtube", "abc123")
    assert len(replaced) == 1 and replaced[0][1] == "deleted.json" and replaced[0][0] != "deleted.json"
    assert json.loads(path.read_text(encoding="utf-8")) == [OTHERS[1]]


def test_take_off_that_cannot_write_leaves_the_list_as_it_was(repo, monkeypatch):
    path = write_list(repo, [ENTRY])
    before = path.read_bytes()

    def refuse(a, b):
        raise PermissionError("locked")
    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(deleted.ListNotUpdated):  # a failed rewrite is told apart from "it was not on the list"
        take_off(repo, "youtube", "abc123")
    assert path.read_bytes() == before
    assert [p.name for p in repo.iterdir() if "tmp" in p.name] == []


def test_the_temp_file_is_a_unique_exclusive_file_in_the_repo_folder(repo, monkeypatch):
    import tempfile

    write_list(repo, [ENTRY, OTHERS[1]])
    made = []
    real = tempfile.mkstemp
    monkeypatch.setattr(tempfile, "mkstemp", lambda **kw: made.append(kw) or real(**kw))
    assert take_off(repo, "youtube", "abc123") is not None
    assert len(made) == 1 and Path(made[0]["dir"]) == repo
    assert made[0]["prefix"] == ".deleted-" and made[0]["suffix"] == ".tmp"


def test_a_file_already_at_the_old_predictable_temp_name_is_never_touched(repo, monkeypatch):
    write_list(repo, [ENTRY, OTHERS[1]])
    lookalikes = [repo / f"deleted.json.tmp-{os.getpid()}", repo / ".deleted-keep.tmp"]
    for each in lookalikes:
        each.write_bytes(b"someone else's file")
    assert take_off(repo, "youtube", "abc123") is not None  # success leaves them alone
    monkeypatch.setattr(os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError("locked")))
    write_list(repo, [ENTRY])
    with pytest.raises(deleted.ListNotUpdated):  # and so does a failure: only its own temp file is removed
        take_off(repo, "youtube", "abc123")
    assert all(each.read_bytes() == b"someone else's file" for each in lookalikes)
    assert sorted(p.name for p in repo.iterdir() if "tmp" in p.name) == sorted(each.name for each in lookalikes)


# -- a deleted video is refused with its date and title ---------------------------------------------------------


def test_deleted_video_refused_with_date_and_title(ctx, line, repo, ytdlp_calls, engine_calls):
    write_list(repo, [ENTRY])
    item = start(line, "https://youtu.be/abc123?si=x", "Python")
    outcome = process(item, ctx)
    assert outcome == Outcome("deleted", None, "You deleted this on 2026-11-03: How to tie a bowline knot",
                              "How to tie a bowline knot", "youtube", url="https://youtu.be/abc123?si=x",
                              topic="Python", deleted_on=date(2026, 11, 3), video_id="abc123")  # (the id: Bring back my note)
    calls = ytdlp_calls()
    assert len(calls) == 1 and "-j" in calls[0]  # the details only: no download
    assert downloads(calls) == [] and engine_calls() == []
    assert not (repo / "youtube").exists() and line.outbox_pending() == []
    assert json.loads((repo / "deleted.json").read_text(encoding="utf-8")) == [ENTRY]  # a refusal changes nothing


def test_the_refusal_comes_after_the_details_and_before_the_duplicate_check(ctx, line, repo, monkeypatch):
    write_list(repo, [ENTRY])
    order = []
    monkeypatch.setattr(worker, "find_deleted", lambda *a: order.append("deleted") or find_deleted(*a))
    real = worker.find_existing
    monkeypatch.setattr(worker, "find_existing", lambda *a: order.append("existing") or real(*a))
    infos = []
    ctx = replace(ctx, on_info=lambda title, platform: infos.append((title, platform)))
    process(start(line), ctx)
    assert infos == [("A talk", "youtube")] and order == ["deleted"]  # the refusal ended it before the duplicate check


def test_work_one_ends_a_refusal_with_no_filed_row_and_tells_finished(ctx, line, repo):
    write_list(repo, [ENTRY])
    line.add(LINK, "")
    told = []
    assert work_one(ctx, told.append)
    snap = line.snapshot()
    assert snap.current is None and snap.waiting == [] and snap.failed == [] and snap.done == 1
    assert line.filed_today() == []
    assert [o.kind for o in told] == ["deleted"]


def test_the_refusal_is_a_reply_with_the_button_not_a_needs_you_row(ctx, line, repo):
    write_list(repo, [ENTRY])
    box = ProgressBox()
    line.add(LINK, "n8n")
    work_one(ctx, finished_reporter(box, today=lambda: date(2026, 11, 19)))
    (reply,) = box.take_replies()
    assert reply == Reply("plain", "You deleted this on 3 Nov: How to tie a bowline knot (YouTube).",
                          again=(LINK, "n8n"), restore_video=("youtube", "abc123"))  # File it anyway, and Bring back my note
    assert line.snapshot().failed == []


def test_a_refusal_in_an_earlier_year_names_the_year(ctx, line, repo):
    write_list(repo, [{**ENTRY, "deleted_on": "2025-11-03"}])
    box = ProgressBox()
    line.add(LINK, "")
    work_one(ctx, finished_reporter(box, today=lambda: date(2026, 11, 19)))
    assert box.take_replies()[0].text == "You deleted this on 3 Nov 2025: How to tie a bowline knot (YouTube)."


def test_a_title_missing_from_the_entry_falls_back_to_the_videos_own(ctx, line, repo):
    write_list(repo, [{**ENTRY, "title": ""}])
    outcome = process(start(line), ctx)
    assert outcome.kind == "deleted" and outcome.title == "A talk"


def test_a_video_not_on_the_list_is_filed_as_before(ctx, line, repo):
    write_list(repo, [{**ENTRY, "video_id": "other"}])
    outcome = process(start(line), ctx)
    assert outcome.kind == "filed" and (repo / NOTE).is_file()
    assert json.loads((repo / "deleted.json").read_text(encoding="utf-8")) == [{**ENTRY, "video_id": "other"}]
    assert line.outbox_pending() == [(NOTE, sha_of(repo / NOTE))]  # the list did not change: no row for it


def test_a_written_x_post_on_the_list_is_refused_before_its_details(ctx, line, repo, no_video):
    write_list(repo, [{"platform": "x", "video_id": SID, "title": "A short post", "deleted_on": "2026-11-03"}])
    asked = []
    steps = []
    ctx = replace(ctx, get_json=lambda url: asked.append(url) or EMBED, on_step=lambda s, n: steps.append(s))
    outcome = process(start(line, X_LINK), ctx)
    assert outcome.kind == "deleted" and (outcome.title, outcome.platform) == ("A short post", "x")
    assert outcome.url == X_LINK and outcome.deleted_on == date(2026, 11, 3)
    assert asked == [] and steps == ["download"]  # no "details" step: the post's words were never fetched
    assert not (repo / "x").exists() and line.outbox_pending() == []


def test_a_video_post_from_x_on_the_list_is_refused_too(ctx, line, repo, monkeypatch):
    write_list(repo, [{"platform": "x", "video_id": "777", "title": "A clip", "deleted_on": "2026-11-03"}])
    monkeypatch.setenv("FAKE_YTDLP_JSON", json.dumps({"id": "777", "extractor_key": "Twitter", "title": "a clip",
                                                       "uploader": "u", "duration": 84.4,
                                                       "webpage_url": "https://x.com/u/status/777",
                                                       "is_live": False}))
    assert process(start(line, "https://x.com/u/status/777"), ctx).kind == "deleted"


# -- again files it and takes it off the list ----------------------------------------------------------------


def test_again_files_it_and_takes_it_off_the_list(ctx, line, repo, ytdlp_calls):
    path = write_list(repo, [OTHERS[0], ENTRY])
    refused = start(line)
    assert process(refused, ctx).kind == "deleted"  # refused first
    line.done(refused.id)  # what work_one does with it
    assert line.add(LINK, "", again=True) == "added"
    outcome = process(line.next(), ctx)
    assert outcome.kind == "filed" and outcome.note == repo / NOTE
    assert json.loads(path.read_text(encoding="utf-8")) == [OTHERS[0]]
    assert find_deleted(repo, "youtube", "abc123") is None
    # the note's row, then the list's, each with the hash of the bytes now on disk
    assert line.outbox_pending() == [(NOTE, sha_of(repo / NOTE)), ("deleted.json", sha_of(path))]


def test_again_with_a_video_that_is_not_on_the_list_adds_no_list_row(ctx, line, repo):
    write_list(repo, OTHERS)
    process(start(line, LINK, again=True), ctx)
    assert [rel for rel, _ in line.outbox_pending()] == [NOTE]


def test_a_filed_video_comes_off_the_list_even_without_again_when_it_got_through(ctx, line, repo, monkeypatch):
    """An entry a session adds after the refusal check ran does not stop the filing, and it still comes off the list
    once the note is filed (the entry would otherwise outlive its note)."""
    write_list(repo, [ENTRY])
    monkeypatch.setattr(worker, "find_deleted", lambda *a: None)  # the refusal check ran before the entry was there
    assert process(start(line), ctx).kind == "filed"
    assert json.loads((repo / "deleted.json").read_text(encoding="utf-8")) == []


def test_a_written_x_post_filed_again_comes_off_the_list(ctx, line, repo, no_video):
    path = write_list(repo, [{"platform": "x", "video_id": SID, "title": "A short post", "deleted_on": "2026-11-03"}])
    ctx = replace(ctx, get_json=lambda url: EMBED)
    outcome = process(start(line, X_LINK, again=True), ctx)
    assert outcome.kind == "filed"
    assert json.loads(path.read_text(encoding="utf-8")) == []
    assert [rel for rel, _ in line.outbox_pending()] == [outcome.note.relative_to(repo).as_posix(), "deleted.json"]


LOCKED_WORDS = ("deleted.json could not be updated, so A talk is still on the deleted list. It comes off the next "
                "time it is filed.")


def test_a_list_that_cannot_be_written_never_fails_the_filing_and_says_so_once(ctx, line, repo, monkeypatch, seen):
    write_list(repo, [ENTRY])
    monkeypatch.setattr(os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError("locked")))
    outcome = process(start(line, again=True), ctx)
    assert outcome.kind == "filed"
    assert [rel for rel, _ in line.outbox_pending()] == [NOTE]
    assert seen.said == [LOCKED_WORDS]


def test_a_failed_cleanup_is_tried_again_the_next_time_the_video_is_filed(ctx, line, repo, monkeypatch, seen):
    path = write_list(repo, [ENTRY])
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (_ for _ in ()).throw(PermissionError("locked")))
    first = start(line, again=True)
    assert process(first, ctx).kind == "filed"
    line.done(first.id)
    monkeypatch.setattr(os, "replace", real)  # the lock is gone
    again = start(line, again=True)  # filed anyway again: Already filed, and it is still on the list
    assert process(again, ctx).kind == "duplicate"
    assert json.loads(path.read_text(encoding="utf-8")) == []
    assert ("deleted.json", sha_of(path)) in line.outbox_pending()
    assert seen.said == [LOCKED_WORDS]  # told once, for the failure only


def test_a_video_that_ends_as_already_filed_comes_off_the_list_in_the_same_step(ctx, line, repo):
    first = start(line)
    process(first, ctx)  # filed first
    line.done(first.id)
    path = write_list(repo, [OTHERS[0], ENTRY])  # a session lists it afterwards
    again = start(line, again=True)
    outcome = process(again, ctx)
    assert outcome.kind == "duplicate"
    assert json.loads(path.read_text(encoding="utf-8")) == [OTHERS[0]]
    assert line.outbox_pending()[-1] == ("deleted.json", sha_of(path))


def test_a_written_post_that_ends_as_already_filed_comes_off_the_list_too(ctx, line, repo, no_video):
    ctx = replace(ctx, get_json=lambda url: EMBED)
    first = start(line, X_LINK)
    process(first, ctx)
    line.done(first.id)
    path = write_list(repo, [{"platform": "x", "video_id": SID, "title": "A short post", "deleted_on": "2026-11-03"}])
    outcome = process(start(line, X_LINK, again=True), ctx)
    assert outcome.kind == "duplicate" and json.loads(path.read_text(encoding="utf-8")) == []
    assert line.outbox_pending()[-1] == ("deleted.json", sha_of(path))


def test_a_duplicate_of_a_video_that_is_not_on_the_list_adds_no_list_row(ctx, line, repo):
    first = start(line)
    process(first, ctx)
    line.done(first.id)
    line.outbox_remove(NOTE)
    assert process(start(line, again=True), ctx).kind == "duplicate"
    assert line.outbox_pending() == []


def test_a_failed_filing_leaves_the_list_alone(ctx, line, repo, monkeypatch):
    path = write_list(repo, [ENTRY])
    before = path.read_bytes()
    monkeypatch.setattr(worker, "check_note", lambda rel, text: ["a problem"])
    with pytest.raises(worker.StepFailed):
        process(start(line, again=True), ctx)
    assert path.read_bytes() == before and line.outbox_pending() == []


# -- the list's change goes out with the batch ---------------------------------------------------------------------


def test_list_change_committed_with_batch(ctx, line, repo):
    write_list(repo, [OTHERS[0], ENTRY])
    commit_all(repo, "a session deleted a video")
    before = int(git(repo, "rev-list", "--count", "HEAD").stdout)
    line.add(LINK, "", again=True)
    finish = run_worker(ctx)
    wait_for(lambda: line.snapshot().done == 1 and line.outbox_pending() == [])
    finish()
    assert int(git(repo, "rev-list", "--count", "HEAD").stdout) == before + 1  # one commit for the batch
    assert sorted(committed_in_head(repo)) == sorted([NOTE, "deleted.json"])
    assert git(repo, "log", "-1", "--format=%s").stdout.strip() == "transcripts: file 1 note"  # the note, not the list
    assert json.loads(git(repo, "show", "HEAD:deleted.json").stdout) == [OTHERS[0]]
    assert git(repo, "status", "--porcelain").stdout == ""


def test_the_list_row_waits_for_the_batch_like_a_note(ctx, line, repo):
    write_list(repo, [ENTRY])
    commit_all(repo, "a session deleted a video")
    process(start(line, again=True), ctx)
    assert commit.flush_outbox(line, ctx.settings, run).committed == [NOTE, "deleted.json"]


def test_flush_commits_the_list_beside_the_notes_with_the_same_hash_check(line, settings, repo):
    path = write_list(repo, [ENTRY])
    commit_all(repo, "add the list")
    path.write_text("[]\n", encoding="utf-8")
    line.outbox_add("deleted.json", sha_of(path))
    result = flush_outbox(line, settings)
    assert result.committed == ["deleted.json"] and committed_in_head(repo) == ["deleted.json"]
    assert git(repo, "log", "-1", "--format=%s").stdout.strip() == "transcripts: update the deleted list"


def test_flush_leaves_a_list_a_session_changed_out_of_the_batch(line, settings, repo):
    path = write_list(repo, [ENTRY])
    commit_all(repo, "add the list")
    path.write_text("[]\n", encoding="utf-8")
    line.outbox_add("deleted.json", sha_of(path))
    path.write_text(json.dumps([ENTRY, OTHERS[1]]), encoding="utf-8")  # a session edited it meanwhile
    result = flush_outbox(line, settings)
    assert result.committed == [] and result.dropped == [("deleted.json", commit.CHANGED_WHY)]
    assert line.outbox_pending() == [] and git(repo, "status", "--porcelain").stdout.strip() == "M deleted.json"


@pytest.mark.parametrize("rel", ["README.md", "notes/2026-11-02-x.md", "youtube/sub/2026-11-02-x.md", "youtube/x.txt",
                                 "../outside.md", "youtube/../README.md", "Deleted.json", "other/deleted.json",
                                 ".study-transcriber-repo", "youtube\\..\\README.md", "C:/x/y.md", "/etc/x.md"])
def test_nothing_outside_a_platform_folder_or_the_list_is_ever_committed(line, settings, repo, rel):
    """The file is really there with the very hash the row holds, so only the shape of its path can keep it out (a
    check that left it to the hash would pass for the wrong reason)."""
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    target = repo / rel
    sandbox = repo.parent.resolve()
    if not rel.startswith("/") and ":" not in rel and target.resolve().is_relative_to(sandbox):  # never outside the test's folder
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_bytes(b"x\n")
    line.outbox_add(rel, sha_of(target) if target.is_file() else hashlib.sha256(b"x\n").hexdigest())
    path = repo / NOTE  # a real note beside it, so the batch is not empty-handed
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"x\n")
    line.outbox_add(NOTE, hashlib.sha256(b"x\n").hexdigest())
    result = flush_outbox(line, settings)
    assert result.committed == [NOTE]
    assert result.dropped == [(rel, commit._NOT_COMMITTABLE)] and line.outbox_pending() == []
    assert committed_in_head(repo) == [NOTE]
    assert "README.md" in git(repo, "status", "--porcelain").stdout


def test_a_note_in_a_platform_folder_that_is_a_junction_out_of_the_repo_is_never_committed(line, settings, repo, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(repo / "tiktok"), str(outside)], capture_output=True)
    if made.returncode != 0:
        pytest.skip("no junction could be made")
    (outside / "2026-11-02-x.md").write_bytes(b"x\n")
    line.outbox_add("tiktok/2026-11-02-x.md", hashlib.sha256(b"x\n").hexdigest())
    result = flush_outbox(line, settings)
    assert result.committed == [] and result.dropped == [("tiktok/2026-11-02-x.md", commit._NOT_COMMITTABLE)]
    assert git(repo, "log", "--format=%s").stdout.split() == ["first"]


# -- an unreadable list refuses nothing and says so ---------------------------------------------------------------


def test_unreadable_list_refuses_nothing_and_says_so(ctx, line, repo, seen):
    (repo / "deleted.json").write_text("{ not json", encoding="utf-8")
    commit_all(repo, "a broken list")
    line.add(LINK, "")
    finish = run_worker(ctx)
    wait_for(lambda: line.snapshot().done == 1 and line.outbox_pending() == [])
    finish()
    assert (repo / NOTE).is_file()  # filed: nothing was refused
    assert seen.problems and all(problem for problem in seen.problems)  # the window was told, at start and after
    assert (repo / "deleted.json").read_text(encoding="utf-8") == "{ not json"  # and the list was left alone
    assert "deleted.json" not in committed_in_head(repo)


def test_a_readable_list_tells_the_window_there_is_no_problem(ctx, line, repo, seen):
    write_list(repo, [])
    finish = run_worker(ctx)
    wait_for(lambda: bool(seen.problems))
    finish()
    assert seen.problems[0] is None


# -- notes deleted or changed by hand -------------------------------------------------------------------------


def seen_last(seen) -> HandChanges:
    wait_for(lambda: bool(seen.hand))
    return seen.hand[-1]


def test_hand_deleted_note_notice_and_never_committed(ctx, line, repo, seen, monkeypatch):
    monkeypatch.setenv("FAKE_YTDLP_ID_FROM_URL", "1")
    path = file_committed_note(repo)
    path.unlink()
    head = git(repo, "rev-parse", "HEAD").stdout
    line.add("https://example.com/v/other", "")  # a batch goes out while the deletion stands
    finish = run_worker(ctx)
    wait_for(lambda: line.snapshot().done == 1 and line.outbox_pending() == [])
    finish()
    assert seen.hand[0] == HandChanges((NOTE,), (), None)  # at start
    assert seen.hand[-1] == HandChanges((NOTE,), (), None)  # and after the batch
    assert len(seen.hand) >= 2
    assert git(repo, "status", "--porcelain", "--", NOTE).stdout == f" D {NOTE}\n"  # still not staged, not committed
    assert NOTE not in committed_in_head(repo) and git(repo, "rev-parse", "HEAD~1").stdout == head
    assert git(repo, "ls-files", "--", NOTE).stdout.strip() == NOTE  # the deletion is not in the index either


def test_hand_changed_note_left_for_you(ctx, line, repo, seen):
    path = file_committed_note(repo, text='---\ntitle: "n8n error handling in 10 minutes"\n---\nBody\n')
    path.write_text('---\ntitle: "n8n error handling in 10 minutes"\n---\nBody, fixed by hand\n', encoding="utf-8")
    head = git(repo, "rev-parse", "HEAD").stdout
    finish = run_worker(ctx)
    changes = seen_last(seen)
    finish()
    assert changes == HandChanges((), ((NOTE, "n8n error handling in 10 minutes"),), None)
    assert git(repo, "rev-parse", "HEAD").stdout == head and git(repo, "diff", "--cached", "--name-only").stdout == ""
    assert path.read_text(encoding="utf-8").endswith("fixed by hand\n")  # the tool never restores it
    assert seen.said == []


def test_a_note_changed_before_its_batch_is_left_for_you_not_said(ctx, line, repo, seen):
    path = repo / NOTE
    path.parent.mkdir()
    path.write_text('---\ntitle: "A talk"\n---\nas filed\n', encoding="utf-8")
    line.outbox_add(NOTE, sha_of(path))
    path.write_text('---\ntitle: "A talk"\n---\nas a session edited it\n', encoding="utf-8")
    finish = run_worker(ctx)
    wait_for(lambda: line.outbox_pending() == [])
    changes = seen_last(seen)
    finish()
    assert changes.changed == ((NOTE, "A talk"),)
    assert seen.said == []  # no second message: the notice carries it
    assert git(repo, "log", "--format=%s").stdout.split("\n")[0] == "first"  # nothing committed


def test_a_dropped_note_whose_file_is_gone_is_still_said(ctx, line, repo, seen):
    line.outbox_add(NOTE, "0" * 64)  # the file is not there at all
    finish = run_worker(ctx)
    wait_for(lambda: line.outbox_pending() == [] and bool(seen.said))
    finish()
    assert seen.said == [f"commit: {NOTE} was not committed (the file is gone)."]


def test_a_note_still_waiting_in_the_outbox_with_its_hash_is_not_a_change(ctx, line, repo, seen):
    path = repo / NOTE
    path.parent.mkdir()
    path.write_text("x\n", encoding="utf-8")
    line.outbox_add(NOTE, sha_of(path))
    git(repo, "checkout", "-q", "-b", "scratch")  # the commit waits: the repo is not on main
    finish = run_worker(ctx)
    wait_for(lambda: bool(seen.hand))
    finish()
    assert line.outbox_pending() == [(NOTE, sha_of(path))]
    assert all(changes == HandChanges((), (), None) for changes in seen.hand)


def test_the_window_asking_for_the_backup_looks_again_too(ctx, line, repo, seen):
    path = file_committed_note(repo)
    asks = iter([False, False, True])
    finish = run_worker(replace(ctx, wants_backup=lambda: next(asks, False)))
    wait_for(lambda: bool(seen.hand))
    path.unlink()  # deleted by hand after the first look
    wait_for(lambda: seen.hand[-1].deleted == (NOTE,))  # the ask made the next look
    finish()


def test_notices_clear_after_session_commit(ctx, line, repo, seen):
    path = file_committed_note(repo)
    other = file_committed_note(repo, OTHER_NOTE, '---\ntitle: "Another"\n---\nBody\n')
    path.unlink()
    other.write_text('---\ntitle: "Another"\n---\nchanged\n', encoding="utf-8")
    worker._scan_hand_changes(ctx)
    assert seen.hand[-1] == HandChanges((NOTE,), ((OTHER_NOTE, "Another"),), None)
    commit_all(repo, "a session saves both")  # "finish deleting it" and "save it"
    worker._scan_hand_changes(ctx)
    assert seen.hand[-1] == HandChanges((), (), None)


def test_a_session_that_only_staged_its_work_is_not_a_notice(repo):
    path = file_committed_note(repo)
    path.unlink()
    git(repo, "add", "-A")  # staged deletion: the session is mid-way
    assert hand_changes(repo, run) == HandChanges((), (), None)


def test_a_new_note_a_session_staged_is_not_a_notice(repo):
    path = repo / NOTE
    path.parent.mkdir()
    path.write_text("x\n", encoding="utf-8")
    git(repo, "add", "--", NOTE)
    assert hand_changes(repo, run) == HandChanges((), (), None)


# -- hand_changes on its own ------------------------------------------------------------------------------------


def test_hand_changes_finds_the_deleted_and_the_changed_and_nothing_else(repo):
    gone = file_committed_note(repo, "youtube/2026-11-02-gone-1.md", '---\ntitle: "Gone"\n---\nx\n')
    edited = file_committed_note(repo, "tiktok/2026-11-02-edit-2.md", '---\ntitle: "Edited"\n---\nx\n')
    steady = file_committed_note(repo, "x/2026-11-02-steady-3.md", '---\ntitle: "Steady"\n---\nx\n')
    (repo / "README.md").write_text("a readme\n", encoding="utf-8")
    write_list(repo, [ENTRY])
    (repo / "notes").mkdir()
    (repo / "notes" / "2026-11-02-elsewhere.md").write_text("x\n", encoding="utf-8")
    commit_all(repo, "more")
    gone.unlink()
    edited.write_text('---\ntitle: "Edited"\n---\nchanged\n', encoding="utf-8")
    (repo / "README.md").write_text("changed\n", encoding="utf-8")  # outside a platform folder: ignored
    write_list(repo, [])
    (repo / "notes" / "2026-11-02-elsewhere.md").write_text("changed\n", encoding="utf-8")
    found = hand_changes(repo, run)
    assert found == HandChanges(("youtube/2026-11-02-gone-1.md",), (("tiktok/2026-11-02-edit-2.md", "Edited"),), None)
    assert steady.read_text(encoding="utf-8").endswith("x\n")


def test_hand_changes_counts_what_it_found_and_is_empty_on_a_clean_repo(repo):
    file_committed_note(repo)
    assert hand_changes(repo, run) == HandChanges((), (), None)
    (repo / NOTE).unlink()
    assert hand_changes(repo, run).deleted == (NOTE,)  # the check fires on a change, not only on none


def test_hand_changes_sorts_and_reads_the_title_or_falls_back_to_the_file_name(repo):
    file_committed_note(repo, "youtube/2026-11-02-b-2.md", '---\ntitle: "With \\"quotes\\" inside"\n---\nx\n')
    file_committed_note(repo, "youtube/2026-11-02-a-1.md", "no front matter at all\n")
    for name in ("b-2", "a-1"):
        path = repo / f"youtube/2026-11-02-{name}.md"
        path.write_text(path.read_text(encoding="utf-8") + "more\n", encoding="utf-8")
    assert hand_changes(repo, run).changed == (("youtube/2026-11-02-a-1.md", "2026-11-02-a-1.md"),
                                               ("youtube/2026-11-02-b-2.md", 'With "quotes" inside'))


def test_a_long_title_is_cut_and_markup_stays_plain_text(repo):
    rel = "youtube/2026-11-02-a-1.md"
    path = file_committed_note(repo, rel, "---\ntitle: \"<b>x</b> " + "long " * 100 + "\"\n---\nx\n")
    path.write_text(path.read_text(encoding="utf-8") + "more\n", encoding="utf-8")
    (_, title), = hand_changes(repo, run).changed
    assert title.startswith("<b>x</b> long") and len(title) <= 121 and title.endswith("…")


def test_paths_with_spaces_and_unicode_are_found(repo):
    rel = "other/2026-11-02-café vidéo-1.md"
    path = file_committed_note(repo, rel, '---\ntitle: "Café"\n---\nx\n')
    path.unlink()
    assert hand_changes(repo, run).deleted == (rel,)


def test_a_changed_note_waiting_in_the_outbox_is_changed_only_when_its_hash_differs(repo):
    path = file_committed_note(repo)
    path.write_text("edited\n", encoding="utf-8")
    pending = [(NOTE, sha_of(path))]
    assert hand_changes(repo, run, pending) == HandChanges((), (), None)  # the tool filed exactly these bytes
    assert hand_changes(repo, run, [(NOTE, "0" * 64)]).changed == ((NOTE, NOTE.split("/")[1]),)
    assert hand_changes(repo, run, [(OTHER_NOTE, sha_of(path))]).changed  # another note's row does not count


def test_a_git_status_that_fails_changes_nothing_shown(repo):
    def failing(cmd, **kwargs):
        return Result(128, "", "fatal: not a git repository")
    found = hand_changes(repo, failing)
    assert found.deleted == () and found.changed == () and found.problem


def test_a_git_that_cannot_be_run_is_a_problem_not_a_crash(repo):
    def missing(cmd, **kwargs):
        raise FileNotFoundError("git")
    assert hand_changes(repo, missing).problem


def test_a_git_status_that_times_out_is_a_problem(repo):
    assert hand_changes(repo, lambda cmd, **kw: Result(-1, "", "", timed_out=True)).problem


def test_hand_changes_asks_git_with_an_argument_list_and_never_stages_or_commits(repo):
    calls = []

    def spy(cmd, **kwargs):
        calls.append(list(cmd))
        return run(cmd, **kwargs)
    hand_changes(repo, spy)
    assert len(calls) == 1 and calls[0][:3] == ["git", "-C", str(repo)] and "status" in calls[0]
    assert "-z" in calls[0] and not any(word in calls[0] for word in ("add", "commit", "checkout", "restore", "stash"))


def test_the_worker_scan_never_stops_the_worker(ctx, line, repo, seen, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(worker, "hand_changes", broken)
    worker._scan_hand_changes(ctx)  # does not raise
    assert seen.hand == []


def test_the_context_defaults_hear_nothing(settings, tools, line):
    plain = Context(settings, tools, line, lambda: TODAY, lambda s, n: None)
    worker._scan_hand_changes(plain)  # no listener: nothing is needed to run


def test_deleted_json_titles_are_plain_in_the_reply(ctx, line, repo):
    write_list(repo, [{**ENTRY, "title": '<img src="\\\\host\\share\\p.png"> & more'}])
    box = ProgressBox()
    line.add(LINK, "")
    work_one(ctx, finished_reporter(box, today=lambda: TODAY))
    assert '<img src="' in box.take_replies()[0].text  # kept as the characters: the window shows it as plain text
