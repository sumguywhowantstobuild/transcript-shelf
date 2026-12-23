"""The main window: the add box and the replies, Now, the three lists (Waiting, Needs you, Filed today) with their
buttons, notices, and that only the main thread touches a widget. Offscreen Qt; the window is built with its own
clocks so no test waits on real time.

The new lists are tested against ``FakeLine`` (below), a line kept in memory that answers exactly the protocol the
window reads. The tests that use the ``line`` fixture (the real in-memory line and the one on disk) are the ones that
need the logic half's code as well."""

import html
import json
import os
import re
import threading
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_github import response
from fake_inbox import FakeInbox, issue, make_settings, rate_limited
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QTextDocument
from pytestqt.exceptions import TimeoutError as QtTimeoutError
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QFrame, QLabel, QLineEdit, QPushButton, QScrollArea, QWidget,
)

from transcript_shelf import credential, net, opener, progress, theme, ui
from transcript_shelf.background import Background
from transcript_shelf.inbox import InboxChecks
from transcript_shelf.linestore import LineStore
from transcript_shelf.progress import Progress, ProgressBox, Reply
from transcript_shelf.commit import BackupState
from transcript_shelf.notices import ERROR_NOTE, LastOpen, Notice, Recheck
from transcript_shelf.window import MainWindow

LINK = "https://www.tiktok.com/@someone/video/7001"
OTHER_LINK = "https://www.youtube.com/watch?v=abc123"
# Markup and a network path in a title: it must be shown as these exact characters (written raw: two backslashes).
HOSTILE = r'<b>x</b><img src="\\host\share\p.png">'
NOON = time.mktime((2026, 11, 19, 12, 0, 0, 0, 0, -1))  # local time, so "today" is the same in every time zone
LONG_REASON = ("The site changed how it hands out videos, so the download could not start. Nothing was saved; try "
               "again tomorrow, once yt-dlp has had its update, or add the link again then.")


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


class FakeLine:
    """The line as the frozen connection describes it, kept in memory and nothing more: ``add``, ``next``, ``fail``,
    ``done(id, filed)``, ``remove``, ``retry``, ``clear``, ``retry_failed``, ``clear_failed``, ``snapshot`` and
    ``filed_today``. Its items are ``SimpleNamespace`` with every ``Item`` attribute name, its filed rows
    ``SimpleNamespace`` with the ``FiledNote`` names (newest first). ``calls`` records what the window asked of it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.items: dict[int, SimpleNamespace] = {}
        self.queue: list[int] = []
        self.filed_rows: list[SimpleNamespace] = []
        self.finished = 0
        self.calls: list[tuple] = []
        self.filed_today_asked: list[float | None] = []
        self.meta: dict[str, str] = {}
        self._next_id = 1

    # -- building a state quickly (tests only) --

    def seed(self, url: str, topic: str = "", **fields) -> SimpleNamespace:
        """A waiting link, with any ``Item`` field set (title, platform, ...)."""
        with self._lock:
            return self._new(url, topic, **fields)

    def seed_failed(self, url: str, step: str, message: str, topic: str = "", failure: str = "", attempted_device: str = "",
                    **fields) -> SimpleNamespace:
        item = self.seed(url, topic, **fields)
        self.next_specific(item.id)
        self.fail(item.id, step, message, failure, attempted_device)
        return self.items[item.id]

    def next_specific(self, id: int) -> None:
        with self._lock:
            self.queue.remove(id)
            self.items[id] = self._with(self.items[id], state="in_progress", attempts=self.items[id].attempts + 1)

    def _new(self, url: str, topic: str, **fields) -> SimpleNamespace:
        item = SimpleNamespace(id=self._next_id, url=url, topic=topic, state="waiting", step="", message="",
                               run_dir=None, audio=None, attempts=0, interrupted=0, source="paste", file_path=None,
                               file_id=None, again=0, title="", platform="", failure="", attempted_device="")
        for name, value in fields.items():
            assert hasattr(item, name), name
            setattr(item, name, value)
        self._next_id += 1
        self.items[item.id] = item
        self.queue.append(item.id)
        return item

    @staticmethod
    def _with(item: SimpleNamespace, **changes) -> SimpleNamespace:
        return SimpleNamespace(**{**vars(item), **changes})

    # -- the protocol --

    def add(self, url: str, topic: str, *, source: str = "paste", file_path: str | None = None,
            file_id: str | None = None, again: bool = False) -> str:
        with self._lock:
            self.calls.append(("add", url, topic, source, file_path, file_id, again))
            if file_path is None:
                for item in list(self.items.values()):
                    if item.url != url or item.file_path is not None:
                        continue
                    if not again:
                        return "needs you" if item.state == "failed" else "already in the line"
                    if item.state != "failed":
                        self.items[item.id] = self._with(item, again=1)
                        return "already in the line"
                    self.items[item.id] = self._with(item, state="waiting", step="", message="", interrupted=0,
                                                     again=1, topic=topic or item.topic)
                    self.queue.append(item.id)
                    return "added"
            self._new(url, topic, source=source, file_path=file_path, file_id=file_id, again=int(again))
            return "added"

    def next(self):
        with self._lock:
            if not self.queue:
                return None
            id = self.queue.pop(0)
            self.items[id] = self._with(self.items[id], state="in_progress", step="",
                                        attempts=self.items[id].attempts + 1)
            return self.items[id]

    def set_step(self, id: int, step: str) -> None:
        with self._lock:
            self.items[id] = self._with(self.items[id], step=step)

    def set_info(self, id: int, title: str, platform: str) -> None:
        with self._lock:
            self.items[id] = self._with(self.items[id], title=title, platform=platform)

    def set_run_dir(self, id: int, path: str) -> None:
        with self._lock:
            self.items[id] = self._with(self.items[id], run_dir=path)

    def set_audio(self, id: int, path: str) -> None:
        with self._lock:
            self.items[id] = self._with(self.items[id], audio=path)

    def fail(self, id: int, step: str, message: str, failure: str = "", device: str = "") -> None:
        with self._lock:
            if id in self.queue:
                self.queue.remove(id)
            self.items[id] = self._with(self.items[id], state="failed", step=step, message=message, failure=failure,
                                        attempted_device=device)

    def done(self, id: int, filed=None) -> None:
        with self._lock:
            if id in self.queue:
                self.queue.remove(id)
            del self.items[id]
            self.finished += 1
            if filed is not None:
                self.filed_rows.insert(0, filed)

    def remove(self, id: int):
        with self._lock:
            self.calls.append(("remove", id))
            item = self.items.get(id)
            if item is None or item.state != "waiting":
                return None
            del self.items[id]
            self.queue.remove(id)
            return item

    def retry(self, id: int, again: bool = False) -> bool:
        with self._lock:
            self.calls.append(("retry", id))
            item = self.items.get(id)
            if item is None or item.state != "failed":
                return False
            self.items[id] = self._with(item, state="waiting", step="", message="", interrupted=0,
                                        again=1 if again else item.again, failure="", attempted_device="")
            self.queue.append(id)
            return True

    def clear(self, id: int):
        with self._lock:
            self.calls.append(("clear", id))
            item = self.items.get(id)
            if item is None or item.state != "failed":
                return None
            del self.items[id]
            return item

    def retry_failed(self) -> int:
        with self._lock:
            self.calls.append(("retry_failed",))
            failed = [i for i in self.items.values() if i.state == "failed"]
            for item in failed:
                self.items[item.id] = self._with(item, state="waiting", step="", message="", interrupted=0, failure="",
                                                 attempted_device="")
                self.queue.append(item.id)
            return len(failed)

    def clear_failed(self) -> list:
        with self._lock:
            self.calls.append(("clear_failed",))
            failed = [i for i in self.items.values() if i.state == "failed"]
            for item in failed:
                del self.items[item.id]
            return failed

    def snapshot(self):
        with self._lock:
            current = next((i for i in self.items.values() if i.state == "in_progress"), None)
            waiting = [self.items[i] for i in self.queue]
            failed = sorted((i for i in self.items.values() if i.state == "failed"), key=lambda i: i.id)
            return SimpleNamespace(done=self.finished, current=current, waiting=waiting, failed=failed)

    def filed_today(self, now: float | None = None) -> list:
        with self._lock:
            self.filed_today_asked.append(now)
            day = date.fromtimestamp(time.time() if now is None else now)
            return [f for f in self.filed_rows if date.fromtimestamp(f.filed_at) == day]

    def filed_since(self, at: float) -> int:
        with self._lock:
            return sum(1 for f in self.filed_rows if f.filed_at >= at)

    def filed_remove(self, rel: str, folder: str | None = None) -> list:
        with self._lock:
            self.calls.append(("filed_remove", rel, folder))
            gone = [f for f in self.filed_rows if f.rel == rel and f.folder in (None, folder)]
            self.filed_rows = [f for f in self.filed_rows if f not in gone]
            return gone

    def filed_add(self, note) -> None:
        with self._lock:
            self.calls.append(("filed_add", note.rel))
            self.filed_rows.insert(0, note)

    def meta_get(self, key: str) -> str | None:
        with self._lock:
            return self.meta.get(key)

    def meta_set(self, key: str, value: str) -> None:
        with self._lock:
            self.meta[key] = value

    def put_back(self, id: int) -> bool:
        with self._lock:
            self.calls.append(("put_back", id))
            item = self.items.get(id)
            if item is None or item.state != "in_progress":
                return False
            self.items[id] = self._with(item, state="waiting", step="")
            self.queue.insert(0, id)
            return True


@pytest.fixture(autouse=True)
def look(qapp):
    """The windows are built in the real look (fonts, palette, style sheet), as the tool shows them."""
    theme.apply(qapp, "dark")


@pytest.fixture
def box():
    return ProgressBox()


@pytest.fixture
def clock():
    return Clock(1000.0)


@pytest.fixture
def wall():
    return Clock(NOON)


@pytest.fixture
def opened():
    return []


@pytest.fixture
def fake():
    return FakeLine()


@pytest.fixture
def repo(tmp_path):
    return tmp_path / "transcripts"


def _builder(qtbot, line, box, clock, wall, opened, tmp_path, repo):
    def build(notices=(), blocked=False, open_outside=None, repo=repo, tags=list, poll_ms=20, last_open=None,
              recheck=None, keep_as="library", device_switcher=None, device_of=lambda: "gpu", inbox=None,
              settings_now=lambda: None, settings_screen=None, caption_file=None):
        window = MainWindow(line, box, list(notices), blocked, open_outside or opened.append, tmp_path / "home", repo,
                            tags, clock=clock, wall=wall, poll_ms=poll_ms, last_open=last_open, recheck=recheck,
                            keep_as=keep_as, device_switcher=device_switcher, device_of=device_of, inbox=inbox,
                            settings_now=settings_now, settings_screen=settings_screen, caption_file=caption_file)
        qtbot.addWidget(window)
        window.show()
        return window
    return build


@pytest.fixture
def make(qtbot, line, box, clock, wall, opened, tmp_path, repo):
    """A window on the real line fixture (the in-memory line and the one on disk)."""
    return _builder(qtbot, line, box, clock, wall, opened, tmp_path, repo)


@pytest.fixture
def make_fake(qtbot, fake, box, clock, wall, opened, tmp_path, repo):
    """A window on the fake line."""
    return _builder(qtbot, fake, box, clock, wall, opened, tmp_path, repo)


def label(window, name) -> QLabel:
    found = window.findChild(QLabel, name)
    assert found is not None, name
    return found


def add(window, qtbot, text):
    window.addBox.setText(text)
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)


def wait_for(qtbot, condition):
    qtbot.waitUntil(condition, timeout=3000)


def filed(title="A title", platform="tiktok", tags=("python", "data"), rel="tiktok/2026-11-19-a.md", at=NOON, folder=None):
    return SimpleNamespace(rel=rel, title=title, platform=platform, tags=tuple(tags), filed_at=at, folder=folder)


# ---- the frame of the window ------------------------------------------------------------------------------------

def test_window_frame_names_and_words(make):
    window = make()
    assert window.windowTitle() == "Transcript Shelf"
    assert (window.width(), window.height()) == (1040, 760)
    assert (window.minimumWidth(), window.minimumHeight()) == (400, 520)  # the narrow layout fits down to 400
    assert window.addBox.accessibleName() == "Link or video file"
    assert window.addBox.placeholderText() == "Paste a link, then tags · or drop a video file"
    assert window.addButton.text() == "Add"
    assert isinstance(window.addBox, QLineEdit)
    for name in ("replyLine", "nowElapsed", "nowSite", "nowTitle", "nowDetail", "nowPercent", "filedHeader",
                 "filedEmpty", "chip0", "chip1", "chip2", "waitingHeader", "waitingEmpty", "needsHeader",
                 "needsEmpty"):
        assert isinstance(window.findChild(QLabel, name), QLabel), name
    assert isinstance(window.replyButton, QPushButton)
    assert window.replyButton.text() == "Open note"
    for name in ("notices", "nowPanel", "nowChips", "nowBar", "filedList", "waitingList", "needsList", "waitingBox",
                 "needsBox", "filedBox"):
        assert window.findChild(QWidget, name) is not None, name


def test_reply_line_is_hidden_until_the_first_reply(make, qtbot):
    window = make()
    assert not window.replyLine.isVisible()
    assert not window.replyButton.isVisible()
    add(window, qtbot, LINK)
    assert window.replyLine.isVisible()


# ---- the add box ------------------------------------------------------------------------------------------------

def test_add_box_adds_and_replies_number(make, qtbot, line):
    window = make()
    add(window, qtbot, f"{LINK}  Python, Data")
    assert window.replyLine.text() == "› Added as number 1, tags: python, data. Its title shows once the download starts."
    assert window.replyLine.property("kind") == "plain"
    assert window.addBox.text() == ""
    assert [item.url for item in line.snapshot().waiting] == [LINK]
    window.addBox.setText(OTHER_LINK)
    qtbot.mouseClick(window.addButton, Qt.MouseButton.LeftButton)  # the Add button does what Enter does
    assert window.replyLine.text() == "› Added as number 2. Its title shows once the download starts."
    assert len(line.snapshot().waiting) == 2
    add(window, qtbot, LINK)
    assert window.replyLine.text() == f"› Already waiting as number 1: {LINK}"


def test_add_box_reply_while_blocked(make, qtbot, line):
    window = make(blocked=True)
    add(window, qtbot, f"{LINK} python")
    assert window.replyLine.text() == "› Added as number 1. It starts once the problem is fixed."
    assert len(line.snapshot().waiting) == 1  # kept for later


def test_add_box_refuses_non_link(make, qtbot, line):
    window = make()
    add(window, qtbot, "not a link at all")
    assert window.replyLine.text() == "› That isn't a link or a video file."
    assert window.replyLine.property("kind") == "bad"
    assert window.addBox.text() == ""
    assert line.snapshot().waiting == []
    add(window, qtbot, f"{LINK} -rf")
    assert window.replyLine.text() == "› Not added: the topic starts with a dash."
    assert window.replyLine.property("kind") == "bad"


def test_empty_box_asks_for_a_link_and_keeps_what_was_typed(make, qtbot):
    window = make()
    add(window, qtbot, "   ")
    assert window.replyLine.text() == "› Paste a link first, or drop a video file on the window."
    assert window.addBox.text() == "   "  # the one reply that leaves the box alone


def test_already_filed_reply_has_open_note(make, qtbot, box, opened, repo):
    window = make()
    note = repo / "tiktok" / "2026-11-19-a.md"
    box.reply(Reply("plain", "Already filed: A title (TikTok)", note))
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    assert window.replyLine.text() == "› Already filed: A title (TikTok)"
    assert window.replyButton.text() == "Open note"
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    assert opened == [note]
    box.say("Added as number 3.")  # a reply with no note hides the button again
    wait_for(qtbot, lambda: not window.replyButton.isVisible())


@pytest.mark.parametrize("error", [OSError("no app"), ValueError("not allowed")])
def test_open_note_that_cannot_open_says_so(make, qtbot, box, error, repo):
    def refuse(target):
        raise error
    window = make(open_outside=refuse)
    box.reply(Reply("ok", "Filed: A title (TikTok)", repo / "tiktok" / "a.md"))
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    assert window.replyLine.property("kind") == "ok"
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› That note could not be opened."
    assert window.replyLine.property("kind") == "bad"
    assert not window.replyButton.isVisible()


def test_the_last_reply_from_the_box_shows(make, qtbot, box):
    window = make()
    box.say("first")
    box.reply(Reply("bad", "second"))
    wait_for(qtbot, lambda: window.replyLine.text() == "› second")
    assert window.replyLine.property("kind") == "bad"
    assert box.take_replies() == []  # the window took them all


def test_quit_typed_in_the_box_closes_the_window(make, qtbot):
    window = make()
    add(window, qtbot, "quit")
    assert not window.isVisible()


def test_bring_to_front_replies_and_restores_a_minimised_window(make):
    window = make()
    window.showMinimized()
    assert window.isMinimized()
    window.bring_to_front()
    assert not window.isMinimized()
    assert window.replyLine.text() == "› Already open: brought to the front."
    assert window.replyLine.property("kind") == "plain"


# ---- Now ---------------------------------------------------------------------------------------------------------

def chip_states(window):
    return [label(window, f"chip{i}").property("state") for i in range(3)]


def test_now_idle_shows_only_the_sentence(make, qtbot):
    window = make()
    wait_for(qtbot, lambda: window.nowDetail.text() == "Idle.")
    assert not window.nowChips.isVisible()
    assert not window.nowTitle.isVisible()
    assert not window.nowSite.isVisible()
    assert not window.nowBar.isVisible()
    assert not window.nowPercent.isVisible()
    assert window.nowElapsed.text() == ""
    assert window.nowPanel.minimumHeight() == 112


def test_now_idle_while_blocked(make, qtbot):
    window = make(blocked=True)
    wait_for(qtbot, lambda: window.nowDetail.text() == "Waiting for the problem above to be fixed.")


def test_now_shows_step_progress_from_box(make, qtbot, box, clock):
    window = make()
    box.set(Progress("download", 1000.0, None))
    box.set_info("A title", "tiktok")
    box.set_bytes(3_400_000)
    clock.now = 1012.0
    wait_for(qtbot, lambda: window.nowElapsed.text() == "download · 0:12")
    assert window.nowDetail.text() == "3.4 MB so far"
    assert (window.nowSite.text(), window.nowTitle.text()) == ("TikTok", "A title")
    assert window.nowChips.isVisible() and window.nowTitle.isVisible()
    assert chip_states(window) == ["active", "waiting", "waiting"]
    assert [label(window, f"chip{i}").text() for i in range(3)] == ["DOWNLOAD", "TRANSCRIBE", "FILE"]
    assert not window.nowBar.isVisible() and not window.nowPercent.isVisible()

    box.set(Progress("transcribe", 1012.0, 886))
    clock.now = 1020.0
    wait_for(qtbot, lambda: window.nowElapsed.text() == "transcribe · 0:08")
    assert window.nowDetail.text() == "getting ready"
    assert chip_states(window) == ["done", "active", "waiting"]
    assert not window.nowBar.isVisible()

    box.set_progress(570, 886)
    wait_for(qtbot, lambda: window.nowPercent.text() == "64%")
    assert window.nowDetail.text() == "at 9:30 of 14:46"
    assert window.nowBar.isVisible() and window.nowPercent.isVisible()
    assert window.nowBar.fraction() == pytest.approx(570 / 886)
    kinds = window.nowBar.block_kinds()
    assert len(kinds) == 48 and kinds.count("lead") == 1 and kinds.index("lead") == 30  # round(0.643 * 48) - 1

    box.set(Progress("transcribe", 1012.0, None))  # a video whose length nobody knows: no bar, no percent
    box.set_progress(563, 0)
    wait_for(qtbot, lambda: window.nowDetail.text() == "at 9:23 · length not known")
    assert not window.nowBar.isVisible() and not window.nowPercent.isVisible()

    box.set(Progress("write", 1030.0, 886))
    clock.now = 1031.0
    wait_for(qtbot, lambda: window.nowElapsed.text() == "file · 0:01")
    assert window.nowDetail.text() == "checking and writing the note"
    assert chip_states(window) == ["done", "done", "active"]

    box.set(None)
    wait_for(qtbot, lambda: window.nowDetail.text() == "Idle.")
    assert not window.nowChips.isVisible() and not window.nowTitle.isVisible()


# ---- Filed today -------------------------------------------------------------------------------------------------

def rows(window):
    return window.filedList.findChildren(QFrame, "filedRow")


def row_texts(row):
    return [label(row, name).text() for name in ("filedTitle", "filedMeta", "filedAge")]


def test_filed_row_shows_title_site_tags(make_fake, qtbot, fake, wall):
    window = make_fake()
    wait_for(qtbot, lambda: window.filedHeader.text() == "FILED TODAY 0")
    assert window.filedEmpty.isVisible()
    assert window.filedEmpty.text() == "Nothing filed today."
    fake.done(fake.seed("https://a").id, filed("First", "tiktok", ("python", "data"), at=NOON - 300))
    fake.done(fake.seed("https://b").id, filed("Second", "youtube", (), at=NOON - 7300))
    fake.filed_rows.sort(key=lambda f: -f.filed_at)  # the line answers newest first
    wait_for(qtbot, lambda: len(rows(window)) == 2)
    assert window.filedHeader.text() == "FILED TODAY 2"
    assert not window.filedEmpty.isVisible()
    assert [row_texts(r) for r in rows(window)] == [
        ["First", "TikTok · python, data", "5m"], ["Second", "YouTube", "2h"]]  # the line's order is kept
    wall.now = NOON + 30  # the age moves on without any new filing
    fake.filed_rows.insert(0, filed("Third", "x", ("a",), at=NOON + 20))
    wait_for(qtbot, lambda: len(rows(window)) == 3)
    assert row_texts(rows(window)[0]) == ["Third", "X · a", "now"]
    assert row_texts(rows(window)[1])[2] == "5m"


def test_filed_list_asks_the_line_for_today_with_the_wall_clock(make_fake, qtbot, fake, wall):
    fake.filed_rows += [filed("Yesterday", at=NOON - 86400), filed("Today", at=NOON - 60)]
    fake.filed_rows.sort(key=lambda f: -f.filed_at)
    window = make_fake()
    wait_for(qtbot, lambda: window.filedHeader.text() == "FILED TODAY 1")
    assert [row_texts(r)[0] for r in rows(window)] == ["Today"]
    assert fake.filed_today_asked and all(asked == NOON for asked in fake.filed_today_asked)
    wall.now = NOON + 86400  # the next day: the line's answer is empty, so the list empties
    wait_for(qtbot, lambda: window.filedHeader.text() == "FILED TODAY 0")
    assert fake.filed_today_asked[-1] == NOON + 86400
    assert window.filedEmpty.isVisible()


def test_a_very_long_reply_does_not_widen_the_window(make_fake, qtbot, box, fake):
    long_url = "https://example.com/" + "a" * 2000
    fake.seed(long_url, "t" * 300, title="W" * 3000)
    fake.seed_failed("https://example.com/f", "download", "R" * 3000, title="F" * 3000)
    fake.done(fake.seed("https://c").id, filed("U" * 3000, tags=("v" * 500,)))
    started = time.monotonic()
    window = make_fake()
    box.say("Already waiting as number 1: " + long_url)
    box.set(Progress("download", 1000.0, None))
    box.set_info("T" * 3000, "other")
    timeline: list[tuple[str, float]] = []

    def state() -> str:
        return (f"timeline {timeline}; reply visible {window.replyLine.isVisible()}, title ok "
                f"{window.nowTitle.text() == 'T' * 3000}, rows filed/waiting/needs {len(rows(window))}/"
                f"{len(waiting_rows(window))}/{len(needs_rows(window))}, window timer active {window._timer.isActive()} "
                f"every {window._timer.interval()} ms, width {window.width()}, narrow {window._narrow}")

    def stage(name, condition):
        """One wait, named: a timeout says which stage it was and what the window looked like (the cause of the one failure
        seen in a full run, 'waitUntil timed out', could not be told from the generic message)."""
        try:
            wait_for(qtbot, condition)
        except QtTimeoutError:  # pytest-qt's, which is not an AssertionError (the old handler here never caught it)
            pytest.fail(f"stuck waiting for {name} after {time.monotonic() - started:.2f} s; {state()}")
        timeline.append((name, round(time.monotonic() - started, 2)))

    stage("the reply and the title", lambda: window.replyLine.isVisible() and window.nowTitle.text() == "T" * 3000)
    stage("one row in each list", lambda: len(rows(window)) == 1 and len(waiting_rows(window)) == 1
          and len(needs_rows(window)) == 1)
    # Judged once the layout has settled: in 4 of about 12 full runs during Task 22 the hint read 463 at this point
    # and the test passed on re-run (cause unknown; never reproduced on demand). Long text that really widens the
    # window never settles, so it still fails here, and the message names the widest parts for the next look.
    try:
        stage("the layout to settle", lambda: window.centralWidget().minimumSizeHint().width() <= window.minimumWidth())
    except pytest.fail.Exception:  # the stage said what it waited for; add which parts are the widest
        widest = sorted(((w.minimumSizeHint().width(), type(w).__name__, w.objectName())
                         for w in window.centralWidget().findChildren(QWidget) if w.isVisible()), reverse=True)[:8]
        pytest.fail(f"hint {window.centralWidget().minimumSizeHint().width()} > {window.minimumWidth()}; widest: {widest}; "
                    f"{state()}")
    assert window.replyLine.text().startswith("› Already waiting")


RECYCLE_WORDS = ("Not deleted: the Recycle Bin on this drive is off or too small, and Transcript Shelf never deletes a note "
                 "for good. Delete it yourself in File Explorer if you're sure.")


def test_a_long_reply_wraps_onto_a_second_line_instead_of_being_cut(make_fake, qtbot):
    """Plan 4 design, "When it goes wrong": a reply too long for the line runs onto a second one; nothing is cut."""
    window = make_fake()
    window.show_reply(Reply("plain", "Added as number 3."))
    QApplication.processEvents()
    assert window.replyLine.shown_lines() == ["› Added as number 3."]
    one_line = window.replyRow.height()
    window.show_reply(Reply("bad", RECYCLE_WORDS))
    QApplication.processEvents()
    lines = window.replyLine.shown_lines()
    assert len(lines) == 2 and " ".join(lines) == "› " + RECYCLE_WORDS  # broken at a space, every word shown
    wait_for(qtbot, lambda: window.replyRow.height() > one_line)  # (the row grows on the layout's next pass)
    assert window.replyLine.height() >= 2 * window.replyLine.fontMetrics().height()
    assert window.replyLine.geometry().right() <= window.replyRow.width() - 16  # inside the row's own margin
    window.show_reply(Reply("plain", "Added as number 4."))
    wait_for(qtbot, lambda: window.replyRow.height() == one_line)  # a short reply after it: one line tall again


def test_a_long_reply_keeps_its_button_inside_the_window(make_fake, qtbot, repo):
    window = make_fake()
    window.show_reply(progress.obsidian_unknown_reply(Path("C:/Users/Someone With A Long Name/Documents/My Transcripts "
                                                           "Folder/Videos I Saved This Year")))
    QApplication.processEvents()
    lines = window.replyLine.shown_lines()
    assert len(lines) >= 2 and lines[-1].endswith("press Open in Obsidian again.")
    button = window.replyButton
    assert button.isVisible() and button.text() == "Copy folder"
    assert button.geometry().right() <= window.replyRow.width() - 16
    assert button.geometry().left() >= window.replyLine.geometry().right()  # beside the words, never over them


def test_a_reply_with_a_very_long_link_breaks_inside_it_and_ends_in_an_ellipsis_after_four_lines(make_fake, qtbot):
    window = make_fake()
    text = "Already waiting as number 1: https://example.com/" + "a" * 2000
    window.show_reply(Reply("plain", text))
    QApplication.processEvents()
    lines = window.replyLine.shown_lines()
    assert len(lines) == 4 and lines[0].startswith("› Already waiting as number 1: ") and lines[-1].endswith("…")
    room = window.replyLine.width()
    assert all(window.replyLine.fontMetrics().horizontalAdvance(line) <= room for line in lines)
    assert window.replyLine.text() == "› " + text  # the whole reply is still the label's text (and its tip)
    wait_for(qtbot, lambda: window.replyLine.height() >= 4 * window.replyLine.fontMetrics().lineSpacing() - 2)
    assert window.width() == 1040


def test_a_wrapped_reply_keeps_its_emoji_whole_and_every_word_in_place(make_fake, qtbot):
    """Qt counts a line's characters in UTF-16 units, where an emoji is two and one Python character: the lines are cut by
    those units, so the words after an emoji are neither shifted, dropped nor said twice."""
    window = make_fake()

    def squeezed(text: str) -> str:
        return text.replace(" ", "")

    words = "Filed: " + " ".join(f"\U0001F373 omelette {n} \U0001F9EA test" for n in range(1, 17))
    window.show_reply(Reply("ok", words))
    QApplication.processEvents()
    lines = window.replyLine.shown_lines()
    assert 3 <= len(lines) <= 4 and not lines[-1].endswith("…")
    assert squeezed("".join(lines)) == squeezed("› " + words)

    def fits(shown: list[str]) -> bool:  # a line cut at the wrong place holds more than its width has room for
        metrics, room = window.replyLine.fontMetrics(), window.replyLine.width()
        return all(metrics.horizontalAdvance(line) <= room for line in shown)

    assert fits(lines)
    longer = "Filed: " + " ".join(f"\U0001F373 omelette {n} \U0001F9EA test" for n in range(1, 60))
    window.show_reply(Reply("ok", longer))
    QApplication.processEvents()
    lines = window.replyLine.shown_lines()
    assert len(lines) == 4 and lines[-1].endswith("…") and "�" not in "".join(lines)  # (no half of an emoji)
    assert fits(lines)
    whole, shown = squeezed("› " + longer), squeezed("".join(lines[:3]))
    assert whole.startswith(shown)  # the first three lines are the reply's own start, nothing moved
    assert whole[len(shown):].startswith(squeezed(lines[-1].removesuffix("…")))  # and the fourth goes on from there


# ---- the lists row ------------------------------------------------------------------------------------------------

def waiting_rows(window):
    return window.waitingList.findChildren(QFrame, "waitingRow")


def needs_rows(window):
    return window.needsList.findChildren(QFrame, "needsRow")


def waiting_texts(row):
    return [label(row, name).text() for name in ("rowNumber", "rowTitle", "rowSub")]


def needs_texts(row):
    return [label(row, name).text() for name in ("rowNumber", "rowTitle", "rowSite", "stepTag", "rowReason")]


def button(row, name) -> QPushButton:
    found = row.findChild(QPushButton, name)
    assert found is not None, name
    return found


def test_three_equal_lists_under_now_with_a_gap_of_twelve(make_fake, qtbot):
    window = make_fake()
    wait_for(qtbot, lambda: window.waitingBox.isVisible() and window.waitingBox.width() > 0)
    boxes = [window.waitingBox, window.needsBox, window.filedBox]
    top = window.nowPanel.mapTo(window, QPoint(0, 0)).y() + window.nowPanel.height()
    lefts = [b.mapTo(window, QPoint(0, 0)).x() for b in boxes]
    assert lefts == sorted(lefts)  # left to right: Waiting, Needs you, Filed today
    widths = [b.width() for b in boxes]
    assert max(widths) - min(widths) <= 1
    assert lefts[1] - (lefts[0] + widths[0]) == 12 and lefts[2] - (lefts[1] + widths[1]) == 12
    for b in boxes:  # under Now, taking the height that is left
        y = b.mapTo(window, QPoint(0, 0)).y()
        assert y - top == 12
        assert y + b.height() >= window.height() - 16
    for b in boxes:
        assert b.findChild(QScrollArea) is not None  # each scrolls on its own


def test_waiting_rows_show_number_title_and_site_or_tags(make_fake, qtbot, fake):
    fake.seed("https://www.tiktok.com/@a/video/1", "python, data")
    fake.seed("https://example.org/page", "", title="A known title", platform="youtube")
    fake.seed("HTTPS://WWW.Instagram.com/reel/xyz")
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 3)
    assert window.waitingHeader.text() == "WAITING 3"
    assert [waiting_texts(r) for r in waiting_rows(window)] == [
        ["1", "tiktok.com/@a/video/1", "TikTok · python, data"],
        ["2", "A known title", "YouTube"],
        ["3", "Instagram.com/reel/xyz", "Instagram"]]
    assert not window.waitingEmpty.isVisible()
    for index, row in enumerate(waiting_rows(window), start=1):
        remove = button(row, "removeButton")
        assert remove.text() == "Remove"
        assert remove.accessibleName() == f"Remove number {index}"
        assert remove.height() == 28
    assert window.waitingHeader.property("tone") == "muted"


def test_empty_lists_say_so(make_fake, qtbot):
    window = make_fake()
    wait_for(qtbot, lambda: window.waitingEmpty.isVisible())
    assert window.waitingEmpty.text() == "Nothing waiting."
    assert window.needsEmpty.text() == "Nothing needs you."
    assert window.needsEmpty.isVisible()
    assert window.waitingHeader.text() == "WAITING 0" and window.needsHeader.text() == "NEEDS YOU 0"
    assert window.needsHeader.property("tone") == "muted"
    assert waiting_rows(window) == [] and needs_rows(window) == []


def test_remove_button_removes_that_link_and_says_how_to_put_it_back(make_fake, qtbot, fake):
    first = fake.seed("https://a.example/1", title="One")
    second = fake.seed("https://a.example/2", title="Two")
    third = fake.seed("https://a.example/3", title="Three")
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 3)
    qtbot.mouseClick(button(waiting_rows(window)[1], "removeButton"), Qt.MouseButton.LeftButton)
    assert fake.calls == [("remove", second.id)]
    assert window.replyLine.text() == "› Removed: https://a.example/2. Paste it again to put it back."
    assert window.replyLine.property("kind") == "plain"
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 2)
    assert [waiting_texts(r)[:2] for r in waiting_rows(window)] == [["1", "One"], ["2", "Three"]]  # numbers close up
    assert window.waitingHeader.text() == "WAITING 2"
    assert [i.id for i in fake.snapshot().waiting] == [first.id, third.id]


def test_refresh_draws_the_line_now_and_says_from_a_command(make_fake, qtbot, fake):
    """The command sent ``refresh`` after adding links (Task 17): the window reads the line again at once, not at its next
    timer tick, and a row the command added says so."""
    window = make_fake(poll_ms=3_600_000)  # drawn once; the timer will not redraw during the test
    assert waiting_rows(window) == []
    fake.seed("https://www.tiktok.com/a", "python", source="command")
    assert waiting_rows(window) == []  # nothing has asked the window to look
    window.refresh()
    assert [waiting_texts(r)[1:] for r in waiting_rows(window)] == [["tiktok.com/a", "TikTok · from a command · python"]]


def test_refresh_does_not_bring_the_window_to_the_front_or_say_anything(make_fake, qtbot, fake):
    window = make_fake(poll_ms=3_600_000)
    before = window.replyLine.text()
    window.refresh()
    assert window.replyLine.text() == before  # "Already open: brought to the front." is the show word's, not this one's


def test_buttons_act_on_the_row_id_never_on_its_number(make_fake, qtbot, fake):
    """The lists are drawn, then the line changes behind the window (the worker takes one, the person removes one by
    typing). A button on the old drawing must hit its own link or nothing, never another one."""
    a = fake.seed("https://a.example/a", title="A")
    b = fake.seed("https://a.example/b", title="B")
    c = fake.seed("https://a.example/c", title="C")
    failed = fake.seed_failed("https://a.example/f", "download", "Gone.", title="F")
    window = make_fake(poll_ms=3_600_000)  # drawn once; the timer will not redraw during the test
    assert [waiting_texts(r)[1] for r in waiting_rows(window)] == ["A", "B", "C"]
    drawn = waiting_rows(window)
    needs = needs_rows(window)
    fake.remove(a.id)  # B is now number 1 in the line, C number 2
    fake.calls.clear()
    qtbot.mouseClick(button(drawn[2], "removeButton"), Qt.MouseButton.LeftButton)  # drawn as number 3: C
    assert fake.calls == [("remove", c.id)]
    assert [i.id for i in fake.snapshot().waiting] == [b.id]  # B untouched
    fake.calls.clear()
    drawn[0].findChild(QPushButton, "removeButton").click()  # A: already gone (the old drawing is still in hand)
    assert fake.calls == [("remove", a.id)]
    assert window.replyLine.text() == "› That link is no longer waiting."
    assert [i.id for i in fake.snapshot().waiting] == [b.id]
    fake.calls.clear()
    fake.clear(failed.id)
    fake.calls.clear()
    needs[0].findChild(QPushButton, "retryButton").click()
    needs[0].findChild(QPushButton, "clearButton").click()
    assert fake.calls == [("retry", failed.id), ("clear", failed.id)]  # the id of the drawn row, nothing else
    assert window.replyLine.text() == "› That link no longer needs you."
    assert [i.id for i in fake.snapshot().waiting] == [b.id]


def test_numbers_follow_run_order_after_removal(make_fake, qtbot, fake):
    for n in range(1, 5):
        fake.seed(f"https://a.example/{n}", title=f"T{n}")
    fake.seed_failed("https://a.example/f1", "download", "Gone.", title="F1")
    fake.seed_failed("https://a.example/f2", "check", "Bad.", title="F2")
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 4 and len(needs_rows(window)) == 2)
    assert [waiting_texts(r)[0] for r in waiting_rows(window)] == ["1", "2", "3", "4"]
    assert [needs_texts(r)[0] for r in needs_rows(window)] == ["5", "6"]  # one running number
    qtbot.mouseClick(button(waiting_rows(window)[0], "removeButton"), Qt.MouseButton.LeftButton)
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 3)
    assert [waiting_texts(r)[:2] for r in waiting_rows(window)] == [["1", "T2"], ["2", "T3"], ["3", "T4"]]
    assert [needs_texts(r)[:2] for r in needs_rows(window)] == [["4", "F1"], ["5", "F2"]]
    assert button(needs_rows(window)[0], "retryButton").accessibleName() == "Retry number 4"
    assert button(needs_rows(window)[1], "clearButton").accessibleName() == "Clear number 5"
    fake.next()  # the worker takes T2: it is running, so it leaves the numbered lists
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 2)
    assert [waiting_texts(r)[:2] for r in waiting_rows(window)] == [["1", "T3"], ["2", "T4"]]
    assert [needs_texts(r)[0] for r in needs_rows(window)] == ["3", "4"]


def test_needs_you_rows_show_step_title_site_and_the_whole_reason(make_fake, qtbot, fake):
    fake.seed("https://w.example/1", title="Waiting one")
    fake.seed_failed("https://www.instagram.com/reel/C8login", "download", "Needs a login.")
    fake.seed_failed("https://www.youtube.com/watch?v=abc", "transcribe", LONG_REASON, title="A long talk",
                     platform="youtube")
    fake.seed_failed("https://example.com/x", "write", "The note could not be saved.", title="Odd")
    fake.seed_failed("https://example.com/y", "mystery", "Something else.", title="No tag")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 4)
    assert window.needsHeader.text() == "NEEDS YOU 4"
    assert window.needsHeader.property("tone") == "danger"
    assert not window.needsEmpty.isVisible()
    texts = [needs_texts(r) for r in needs_rows(window)]
    assert texts == [
        ["2", "instagram.com/reel/C8login", "Instagram", "DOWNLOAD", "Needs a login."],
        ["3", "A long talk", "YouTube", "TRANSCRIBE", LONG_REASON],
        ["4", "Odd", "Other site", "WRITE", "The note could not be saved."],
        ["5", "No tag", "Other site", "", "Something else."]]
    rows_ = needs_rows(window)
    assert label(rows_[0], "rowNumber").property("tone") == "danger"
    assert label(rows_[0], "stepTag").isVisible() and label(rows_[0], "stepTag").height() == 17
    assert not label(rows_[3], "stepTag").isVisible()  # a step with no tag shows no tag
    # The long reason wraps over lines and none of it is cut: it fits inside its row, above the buttons.
    reason = label(rows_[1], "rowReason")
    one_line = label(rows_[0], "rowReason").height()
    assert reason.height() >= 2 * one_line - 2
    assert reason.heightForWidth(reason.width()) <= reason.height()
    retry = button(rows_[1], "retryButton")
    assert reason.geometry().bottom() < retry.geometry().top()
    assert retry.geometry().bottom() <= rows_[1].height()
    assert (retry.text(), button(rows_[1], "clearButton").text()) == ("Retry", "Clear")


def test_retry_all_and_clear_all_show_only_with_two_or_more(make_fake, qtbot, fake):
    window = make_fake()
    wait_for(qtbot, lambda: window.needsEmpty.isVisible())
    assert not window.retryAllButton.isVisible() and not window.clearAllButton.isVisible()
    fake.seed_failed("https://a.example/1", "download", "Gone.")
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    assert not window.retryAllButton.isVisible() and not window.clearAllButton.isVisible()
    fake.seed_failed("https://a.example/2", "download", "Gone.")
    wait_for(qtbot, lambda: window.retryAllButton.isVisible())
    assert window.clearAllButton.isVisible()
    assert (window.retryAllButton.text(), window.clearAllButton.text()) == ("Retry all", "Clear all")


def test_retry_all_and_clear_all(make_fake, qtbot, fake):
    one = fake.seed_failed("https://a.example/1", "download", "Gone.", title="One")
    two = fake.seed_failed("https://a.example/2", "download", "Gone.", title="Two")
    window = make_fake()
    wait_for(qtbot, lambda: window.retryAllButton.isVisible())
    qtbot.mouseClick(window.retryAllButton, Qt.MouseButton.LeftButton)
    assert fake.calls == [("retry_failed",)]
    assert window.replyLine.text() == "› Back in the line: 2 links."
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 2 and needs_rows(window) == [])
    assert not window.retryAllButton.isVisible()
    assert [waiting_texts(r)[:2] for r in waiting_rows(window)] == [["1", "One"], ["2", "Two"]]
    for _ in range(2):  # the worker takes each and it fails again
        fake.fail(fake.next().id, "check", "Bad.")
    wait_for(qtbot, lambda: window.clearAllButton.isVisible())
    fake.calls.clear()
    qtbot.mouseClick(window.clearAllButton, Qt.MouseButton.LeftButton)
    assert fake.calls == [("clear_failed",)]
    assert window.replyLine.text() == "› Cleared 2. Paste a link again to bring it back."
    wait_for(qtbot, lambda: needs_rows(window) == [] and window.needsEmpty.isVisible())


def test_retry_button_puts_that_link_back_and_says_so(make_fake, qtbot, fake):
    plain = fake.seed_failed("https://a.example/1", "download", "Gone.", title="One")
    audio = fake.seed_failed("https://a.example/2", "transcribe", "Stopped.", title="Two", audio="C:/runs/2/a.mp3")
    no_audio = fake.seed_failed("https://a.example/3", "transcribe", "Stopped.", title="Three")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 3)
    qtbot.mouseClick(button(needs_rows(window)[1], "retryButton"), Qt.MouseButton.LeftButton)
    assert fake.calls == [("retry", audio.id)]
    assert window.replyLine.text() == "› Back in the line: Two. The kept audio is reused."
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 1 and len(needs_rows(window)) == 2)
    assert waiting_texts(waiting_rows(window)[0])[:2] == ["1", "Two"]
    assert [needs_texts(r)[:2] for r in needs_rows(window)] == [["2", "One"], ["3", "Three"]]
    qtbot.mouseClick(button(needs_rows(window)[1], "retryButton"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Back in the line: Three"
    qtbot.mouseClick(button(needs_rows(window)[0], "retryButton"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Back in the line: One"
    assert (plain.id, no_audio.id) == (1, 3)


def test_clear_button_clears_that_link_and_says_how_to_bring_it_back(make_fake, qtbot, fake):
    fake.seed_failed("https://a.example/1", "download", "Gone.", title="One")
    two = fake.seed_failed("https://a.example/2", "download", "Gone.", title="Two")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 2)
    qtbot.mouseClick(button(needs_rows(window)[1], "clearButton"), Qt.MouseButton.LeftButton)
    assert fake.calls == [("clear", two.id)]
    assert window.replyLine.text() == "› Cleared: Two. Paste the link again to bring it back."
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    assert not window.retryAllButton.isVisible()  # one is left: the header buttons go


def test_drop_file_button_shows_only_on_download_failures(make_fake, qtbot, fake):
    fake.seed_failed("https://a.example/1", "download", "Gone.", title="One")
    fake.seed_failed("https://a.example/2", "transcribe", "Stopped.", title="Two")
    fake.seed_failed("https://a.example/d", "details", "This X post can't be read.", title="Details")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 3)
    shown = {needs_texts(r)[1]: not button(r, "dropFileButton").isHidden() for r in needs_rows(window)}
    assert shown == {"One": True, "Two": False, "Details": False}
    for row in needs_rows(window):
        assert button(row, "dropFileButton").text() == "Drop file…"
    fake.seed_failed("https://a.example/3", "download", "Gone.", title="Three")  # a redraw makes new rows
    wait_for(qtbot, lambda: len(needs_rows(window)) == 4)
    shown = {needs_texts(r)[1]: not button(r, "dropFileButton").isHidden() for r in needs_rows(window)}
    assert shown == {"One": True, "Two": False, "Details": False, "Three": True}
    order = [b.objectName() for b in needs_rows(window)[0].findChildren(QPushButton)]
    assert order == ["retryButton", "dropFileButton", "openLinkButton", "clearButton"]  # the design's order


def test_open_link_shows_on_every_row_with_a_link(make_fake, qtbot, fake):
    fake.seed_failed("https://a.example/1", "download", "Gone.", title="Download")
    fake.seed_failed("https://a.example/2", "transcribe", "Stopped.", title="Transcribe")
    fake.seed_failed("https://x.com/a/article/3", "details", "This link leads to an X Article.", title="Details")
    fake.seed_failed("https://a.example/4", "transcribe", "Stopped.", file_path="C:/clips/a.mp4")
    fake.seed_failed("", "transcribe", "Stopped.", file_path="C:/clips/b.mp4")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 5)
    shown = {needs_texts(r)[1]: r.findChild(QPushButton, "openLinkButton") is not None for r in needs_rows(window)}
    assert shown == {"Download": True, "Transcribe": True, "Details": True, "a.mp4": True, "b.mp4": False}
    third = button(needs_rows(window)[2], "openLinkButton")
    assert (third.text(), third.accessibleName(), third.isVisible()) == ("Open link", "Open link number 3", True)
    assert third.focusPolicy() == button(needs_rows(window)[2], "retryButton").focusPolicy()


def test_open_link_opens_the_rows_own_link_and_changes_nothing(make_fake, qtbot, fake, opened):
    fake.seed_failed("https://a.example/1", "download", "Gone.", title="One")
    row = fake.seed_failed("https://x.com/a/status/2?s=20&t=a%20b", "details", "Not read.", title="Two")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 2)
    before, reply = fake.snapshot(), window.replyLine.text()
    qtbot.mouseClick(button(needs_rows(window)[1], "openLinkButton"), Qt.MouseButton.LeftButton)
    assert opened == ["https://x.com/a/status/2?s=20&t=a%20b"]
    qtbot.wait(60)
    assert fake.snapshot() == before and fake.items[row.id].state == "failed" and len(needs_rows(window)) == 2
    assert window.replyLine.text() == reply


@pytest.mark.parametrize("link", ["http://a.example/1?u=http://b.example/", "HTTP://a.example/1?u=http://b.example/"])
def test_an_http_link_is_opened_as_https(make_fake, qtbot, fake, opened, link):
    fake.seed_failed(link, "download", "Gone.", title="One")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    qtbot.mouseClick(button(needs_rows(window)[0], "openLinkButton"), Qt.MouseButton.LeftButton)
    assert opened == ["https://a.example/1?u=http://b.example/"]
    assert opener.allowed(opened[0]) and not opener.allowed(link)


@pytest.mark.parametrize("error", [OSError("no app"), ValueError("not allowed")])
def test_a_link_that_cannot_be_opened_says_so(make_fake, qtbot, fake, error):
    def refuse(target):
        raise error
    fake.seed_failed("https://a.example/1", "download", "Gone.", title="One")
    window = make_fake(open_outside=refuse)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    qtbot.mouseClick(button(needs_rows(window)[0], "openLinkButton"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› That link could not be opened."
    assert window.replyLine.property("kind") == "bad" and len(needs_rows(window)) == 1


@pytest.mark.parametrize("width", [400, 879, 880, 1040, 1600])
def test_every_needs_you_button_fits_at_the_smallest_width(make_fake, qtbot, fake, width):
    """The narrow window's tabs (from 400), the narrowest three columns (880) and wider: every button is whole and inside its
    row, none over another, and the window may be as small as it was."""
    offer = engine_row(fake, title="Every button there can be", file_path=None)
    fake.items[offer.id] = fake._with(fake.items[offer.id], step="download")  # no real row offers all five at once
    window = make_fake(device_switcher=Devices(), device_of=lambda: "gpu")
    window.resize(width, 760)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    if window._narrow:
        qtbot.mouseClick(window._tabs["needs"], Qt.MouseButton.LeftButton)
    row = needs_rows(window)[0]
    wait_for(qtbot, lambda: button(row, "clearButton").isVisible())
    qtbot.wait(80)
    buttons = [each for each in row.findChildren(QPushButton) if not each.isHidden()]
    assert [each.objectName() for each in buttons] == [
        "retryButton", "useProcessorButton", "dropFileButton", "openLinkButton", "clearButton"]
    places = [QRect(each.mapTo(row, QPoint(0, 0)), each.size()) for each in buttons]
    for each, place in zip(buttons, places):
        assert each.width() >= each.sizeHint().width() and each.height() >= each.sizeHint().height(), each.text()
        assert row.rect().contains(place), (each.text(), place, row.rect())
    assert not any(a.intersects(b) for n, a in enumerate(places) for b in places[n + 1:])
    assert [(p.y(), p.x()) for p in places] == sorted((p.y(), p.x()) for p in places)  # read in the design's order
    viewport = window.findChild(QScrollArea, "needsScroll").viewport()
    assert row.width() <= viewport.width()  # nothing is off the column's side
    assert (window.minimumWidth(), window.width()) == (400, width)
    assert window.centralWidget().minimumSizeHint().width() <= 400 or not window._narrow


def test_all_rows_reachable_with_200_waiting(make_fake, qtbot, fake):
    for n in range(1, 201):
        fake.seed(f"https://a.example/{n}", title=f"Clip {n}")
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 200)
    assert window.waitingHeader.text() == "WAITING 200"
    scroll = window.findChild(QScrollArea, "waitingScroll")
    bar = scroll.verticalScrollBar()
    assert bar.maximum() > 0
    all_rows = waiting_rows(window)
    assert [waiting_texts(r)[0] for r in all_rows] == [str(n) for n in range(1, 201)]
    viewport = scroll.viewport()
    for row in all_rows:  # every one can be scrolled into view, whole
        scroll.ensureWidgetVisible(row, 0, 0)
        top = row.mapTo(viewport, QPoint(0, 0)).y()
        assert top >= 0 and top + row.height() <= viewport.height(), waiting_texts(row)
    for each in window.findChildren(QLabel):
        assert "more" not in each.text().lower().split()  # no "and N more"
    # Retry all with 200 failures draws and reaches every row of Needs you too.
    for n in range(1, 61):
        fake.seed_failed(f"https://f.example/{n}", "download", "Gone.", title=f"Bad {n}")
    wait_for(qtbot, lambda: len(needs_rows(window)) == 60)
    needs_scroll = window.findChild(QScrollArea, "needsScroll")
    needs_scroll.ensureWidgetVisible(needs_rows(window)[-1], 0, 0)
    assert needs_texts(needs_rows(window)[-1])[0] == "260"


def test_a_redraw_keeps_the_scroll_place(make_fake, qtbot, fake):
    for n in range(1, 101):
        fake.seed(f"https://a.example/{n}", title=f"Clip {n}")
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 100)
    bar = window.findChild(QScrollArea, "waitingScroll").verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    place = bar.value()
    assert place > 0
    viewport = window.findChild(QScrollArea, "waitingScroll").viewport()
    in_view = [r for r in waiting_rows(window) if 0 <= r.mapTo(viewport, QPoint(0, 0)).y() <= viewport.height() - 40]
    assert in_view and in_view[0] is not waiting_rows(window)[0]  # a row the person can see, well down the list
    qtbot.mouseClick(button(in_view[0], "removeButton"), Qt.MouseButton.LeftButton)  # click a row that is on show
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 99)
    qtbot.wait(60)
    assert bar.value() == place


def test_keyboard_focus_moves_to_the_same_button_of_the_next_row(make_fake, qtbot, fake):
    for n in range(1, 6):
        fake.seed(f"https://a.example/{n}", title=f"Clip {n}")
    window = make_fake()
    window.activateWindow()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 5)
    third = button(waiting_rows(window)[2], "removeButton")
    third.setFocus(Qt.FocusReason.TabFocusReason)
    wait_for(qtbot, lambda: QApplication.focusWidget() is third)
    qtbot.keyClick(third, Qt.Key.Key_Space)  # Space presses the focused button
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 4)
    focused = QApplication.focusWidget()
    assert focused is not None and focused.objectName() == "removeButton"
    assert focused.accessibleName() == "Remove number 3"  # Clip 4 moved up into number 3 and has the focus now
    assert waiting_texts(focused.parent())[1] == "Clip 4"
    assert [b.focusPolicy() for b in window.findChildren(QPushButton, "removeButton")] == [Qt.FocusPolicy.TabFocus] * 4


def _focus(window, qtbot, widget):
    window.activateWindow()
    widget.setFocus(Qt.FocusReason.TabFocusReason)
    wait_for(qtbot, lambda: QApplication.focusWidget() is widget)


def test_focus_stays_on_the_same_links_button_when_rows_move(make_fake, qtbot, fake):
    """The worker takes an earlier row: the row at the old place is another link's. Focus follows the link."""
    for name in "ABCD":
        fake.seed(f"https://a.example/{name}", title=name)
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 4)
    _focus(window, qtbot, button(waiting_rows(window)[2], "removeButton"))  # C
    assert fake.next().title == "A"  # the worker takes A: C is now the second row
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 3)
    focused = QApplication.focusWidget()
    assert focused is not None and focused.objectName() == "removeButton"
    assert waiting_texts(focused.parent())[1] == "C"  # not D, which now sits where C's button was
    assert fake.calls == []  # nothing was pressed


def test_focus_goes_to_the_list_when_the_row_left_without_the_users_action(make_fake, qtbot, fake):
    for name in "ABC":
        fake.seed(f"https://a.example/{name}", title=name)
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 3)
    b = fake.snapshot().waiting[1]
    _focus(window, qtbot, button(waiting_rows(window)[1], "removeButton"))
    fake.remove(b.id)  # gone by another route (typed elsewhere, say), not by pressing its button
    fake.calls.clear()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 2)
    focused = QApplication.focusWidget()
    assert not isinstance(focused, QPushButton)  # never another link's button
    assert focused is window.findChild(QScrollArea, "waitingScroll")  # the list itself
    assert fake.calls == []


def test_focus_moves_to_the_next_row_only_after_the_users_own_action_on_it(make_fake, qtbot, fake):
    for name in "ABC":
        fake.seed_failed(f"https://a.example/{name}", "download", "Gone.", title=name)
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 3)
    _focus(window, qtbot, button(needs_rows(window)[1], "clearButton"))  # B's Clear
    qtbot.keyClick(QApplication.focusWidget(), Qt.Key.Key_Space)  # the user presses it
    wait_for(qtbot, lambda: len(needs_rows(window)) == 2)
    focused = QApplication.focusWidget()
    assert focused is not None and focused.objectName() == "clearButton"
    assert needs_texts(focused.parent())[1] == "C"  # the next row's Clear
    # and the last row: its own Clear pressed, nothing is next, so the one before takes the focus
    _focus(window, qtbot, button(needs_rows(window)[1], "clearButton"))
    qtbot.keyClick(QApplication.focusWidget(), Qt.Key.Key_Space)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    assert needs_texts(QApplication.focusWidget().parent())[1] == "A"


def test_a_row_that_stays_keeps_the_focus_when_the_list_is_redrawn_around_it(make_fake, qtbot, fake):
    fake.seed("https://a.example/a", title="A")
    fake.seed_failed("https://a.example/f", "download", "Gone.", title="F")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    _focus(window, qtbot, button(needs_rows(window)[0], "retryButton"))
    fake.seed("https://a.example/b", title="B")  # a waiting link shifts F's number: its row is redrawn
    wait_for(qtbot, lambda: needs_texts(needs_rows(window)[0])[0] == "3")
    focused = QApplication.focusWidget()
    assert focused is not None and focused.objectName() == "retryButton"
    assert needs_texts(focused.parent())[1] == "F"


def test_a_redraw_never_opens_a_window_of_its_own(make_fake, qtbot, fake):
    """A row's widgets are made before they have a parent: showing one then would open it as a top-level window
    (a flash on screen, and the main window loses the focus)."""
    fake.seed("https://a.example/a", title="A")
    fake.seed_failed("https://a.example/f", "download", "Gone.", title="F")
    fake.filed_rows.append(filed("Done"))
    window = make_fake()
    window.activateWindow()
    wait_for(qtbot, lambda: window.isActiveWindow())
    shown = []
    for event in ("waiting", "failed", "filed"):
        if event == "waiting":
            fake.seed("https://a.example/b", title="B")
        elif event == "failed":
            fake.seed_failed("https://a.example/g", "check", "Bad.", title="G")
        else:
            fake.filed_rows.insert(0, filed("Newer", rel="tiktok/n.md", at=NOON + 5))
        qtbot.wait(100)
        shown.append([w.objectName() for w in QApplication.topLevelWidgets() if w.isVisible() and w is not window])
        assert window.isActiveWindow(), event
    assert shown == [[], [], []]


def test_a_list_is_redrawn_only_when_what_it_shows_changed(make_fake, qtbot, fake):
    fake.seed("https://a.example/1", title="One")
    fake.seed_failed("https://a.example/f", "download", "Gone.", title="F")
    fake.done(fake.seed("https://c").id, filed("Done", at=NOON - 10))
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 1 and len(needs_rows(window)) == 1 and len(rows(window)) == 1)
    before = (waiting_rows(window)[0], needs_rows(window)[0], rows(window)[0])
    qtbot.wait(120)  # several polls with nothing new
    assert (waiting_rows(window)[0], needs_rows(window)[0], rows(window)[0]) == before
    fake.seed_failed("https://a.example/g", "check", "Bad.", title="G")  # Needs you changes; the others keep their rows
    wait_for(qtbot, lambda: len(needs_rows(window)) == 2)
    assert waiting_rows(window)[0] is before[0] and rows(window)[0] is before[2]
    assert needs_rows(window)[0] is not before[1]
    again = (waiting_rows(window)[0], needs_rows(window)[0], needs_rows(window)[1])
    fake.filed_rows.insert(0, filed("Newer", rel="tiktok/n.md", at=NOON - 5))  # Filed today changes; the others keep
    wait_for(qtbot, lambda: len(rows(window)) == 2)
    assert (waiting_rows(window)[0], needs_rows(window)[0], needs_rows(window)[1]) == again
    fake.seed("https://a.example/2", title="Two")  # a waiting link shifts the numbers under Needs you too
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 2)
    assert [needs_texts(r)[0] for r in needs_rows(window)] == ["3", "4"]


# ---- Filed today: the buttons --------------------------------------------------------------------------------------

def test_filed_rows_have_an_open_note_button(make_fake, qtbot, fake, opened, repo):
    fake.filed_rows += [filed("First", rel="tiktok/2026-11-19-first.md"), filed("Second", rel="youtube/x.md")]
    window = make_fake()
    wait_for(qtbot, lambda: len(rows(window)) == 2)
    first = button(rows(window)[0], "openNoteButton")
    assert first.text() == "Open note"
    assert first.accessibleName() == "Open note: First"
    assert button(rows(window)[1], "openNoteButton").accessibleName() == "Open note: Second"
    qtbot.mouseClick(button(rows(window)[1], "openNoteButton"), Qt.MouseButton.LeftButton)
    qtbot.mouseClick(first, Qt.MouseButton.LeftButton)
    assert opened == [repo / "youtube/x.md", repo / "tiktok/2026-11-19-first.md"]


@pytest.mark.parametrize("error", [OSError("no app"), ValueError("not allowed")])
def test_a_note_that_cannot_open_says_so(make_fake, qtbot, fake, error):
    def refuse(target):
        raise error
    fake.filed_rows.append(filed("First"))
    window = make_fake(open_outside=refuse)
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    qtbot.mouseClick(button(rows(window)[0], "openNoteButton"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› That note could not be opened."
    assert window.replyLine.property("kind") == "bad"


def test_open_in_obsidian_opens_the_transcripts_folder(make_fake, qtbot, opened, repo):
    window = make_fake()
    assert window.obsidianButton.text() == "Open in Obsidian"
    assert window.obsidianButton.isVisible()
    qtbot.mouseClick(window.obsidianButton, Qt.MouseButton.LeftButton)
    assert opened == [progress.obsidian_url(repo)]
    assert opened[0].startswith("obsidian://open?path=") and "\\" not in opened[0] and " " not in opened[0]


def test_open_in_obsidian_is_hidden_without_a_transcripts_folder(make_fake):
    window = make_fake(repo=None)
    assert window.obsidianButton.isHidden() and not window.obsidianButton.isVisible()


@pytest.mark.parametrize("error", [OSError("no app"), ValueError("not allowed")])
def test_obsidian_that_cannot_open_says_so(make_fake, qtbot, error):
    def refuse(target):
        raise error
    window = make_fake(open_outside=refuse)
    qtbot.mouseClick(window.obsidianButton, Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Obsidian could not be opened."
    assert window.replyLine.property("kind") == "bad"


# ---- Open in Obsidian when Obsidian does not know the folder (Task 21f, live check L7) -------------------------------

OBSIDIAN_WORDS = ("Obsidian doesn't know this folder yet. In Obsidian, use Open folder as vault on {folder}, then press "
                  "Open in Obsidian again.")


@pytest.fixture
def obsidian_list(tmp_path, monkeypatch):
    """Obsidian's vault list in a temporary APPDATA; called with a value it writes the file as that JSON text."""
    appdata = tmp_path / "appdata"
    (appdata / "obsidian").mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(appdata))

    def write(value) -> None:
        text = value if isinstance(value, str) else json.dumps(value)
        (appdata / "obsidian" / "obsidian.json").write_text(text, encoding="utf-8")

    return write


def other_vaults(*paths):
    return {"vaults": {f"id{n}": {"path": str(path), "ts": 1} for n, path in enumerate(paths)}}


@pytest.mark.parametrize("keep_as", ["library", "folder"])
def test_open_in_obsidian_opens_nothing_for_a_folder_missing_from_a_readable_list(make_fake, qtbot, opened, repo, obsidian_list,
                                                                                  keep_as):
    obsidian_list(other_vaults(repo.parent / "somewhere-else"))
    window = make_fake(keep_as=keep_as)
    qtbot.mouseClick(window.obsidianButton, Qt.MouseButton.LeftButton)
    assert opened == []
    assert window.replyLine.text() == "› " + OBSIDIAN_WORDS.format(folder=repo)
    assert window.replyLine.property("kind") == "plain"
    assert window.replyLine.textFormat() == Qt.TextFormat.PlainText


@pytest.mark.parametrize("vaults, expect_obsidian", [
    ("the folder", True),        # Obsidian knows the folder: the note opens there
    ("a parent", True),          # a larger vault holding the folder counts (design D2)
    ("elsewhere", False),        # a readable list without it: Windows' own app, exactly as in 0.2.0 (no reply)
    (None, False),               # no list (no Obsidian, or unreadable): Windows' own app
])
def test_the_rows_open_note_opens_in_obsidian_when_it_knows_the_folder_else_windows_app(
        make_fake, qtbot, fake, opened, repo, obsidian_list, vaults, expect_obsidian):
    paths = {"the folder": [repo], "a parent": [repo.parent], "elsewhere": [repo.parent / "somewhere-else"]}
    if vaults is not None:
        obsidian_list(other_vaults(*paths[vaults]))
    fake.filed_rows.append(filed("First", rel="tiktok/2026-11-19-first.md"))
    window = make_fake()
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    qtbot.mouseClick(button(rows(window)[0], "openNoteButton"), Qt.MouseButton.LeftButton)
    note = repo / "tiktok/2026-11-19-first.md"
    assert opened == [progress.obsidian_url(note) if expect_obsidian else note]
    assert "Obsidian" not in window.replyLine.text()  # the row never shows the "doesn't know this folder" reply


@pytest.mark.parametrize("keep_as", ["library", "folder"])
def test_open_in_obsidian_opens_a_folder_the_list_has(make_fake, qtbot, opened, repo, obsidian_list, keep_as):
    obsidian_list(other_vaults(repo.parent / "somewhere-else", str(repo).upper() + "\\"))  # written another way
    window = make_fake(keep_as=keep_as)
    qtbot.mouseClick(window.obsidianButton, Qt.MouseButton.LeftButton)
    assert opened == [progress.obsidian_url(repo)]
    assert not window.replyRow.isVisible() or "Obsidian" not in window.replyLine.text()


@pytest.mark.parametrize("content", [None, "", "{", "[]", '{"vaults": 5}', '{"vaults": {"a": 5}}'])
def test_open_in_obsidian_opens_as_before_when_the_list_cannot_be_read(make_fake, qtbot, opened, repo, obsidian_list, content):
    if content is not None:
        obsidian_list(content)  # None: no file at all
    window = make_fake()
    qtbot.mouseClick(window.obsidianButton, Qt.MouseButton.LeftButton)
    assert opened == [progress.obsidian_url(repo)]


def test_the_reply_for_an_unknown_folder_offers_to_copy_it_and_copies_only_when_asked(make_fake, qtbot, opened, repo,
                                                                                       obsidian_list):
    obsidian_list(other_vaults(repo.parent / "somewhere-else"))
    window = make_fake()
    QApplication.clipboard().setText("before")
    qtbot.mouseClick(window.obsidianButton, Qt.MouseButton.LeftButton)
    assert QApplication.clipboard().text() == "before"  # nothing is copied by itself
    assert window.replyButton.isVisible() and window.replyButton.text() == "Copy folder"
    assert not window.readButton.isVisible()
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    assert QApplication.clipboard().text() == str(repo)
    assert opened == [] and window.replyLine.text() == "› " + progress.OBSIDIAN_COPIED
    assert window.replyButton.text() == "Copy folder"  # it can be copied again
    obsidian_list(other_vaults(repo))  # the person did it in Obsidian: the same button now opens
    qtbot.mouseClick(window.obsidianButton, Qt.MouseButton.LeftButton)
    assert opened == [progress.obsidian_url(repo)]


def test_a_folder_named_like_markup_is_shown_as_the_characters_it_has(make_fake, qtbot, opened, tmp_path, obsidian_list):
    odd = tmp_path / "<b>bold</b>&amp;<img src=x>"
    obsidian_list(other_vaults(tmp_path / "somewhere-else"))
    window = make_fake(repo=odd)
    qtbot.mouseClick(window.obsidianButton, Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› " + OBSIDIAN_WORDS.format(folder=odd)
    assert window.replyLine.textFormat() == Qt.TextFormat.PlainText and opened == []


def test_the_vault_list_is_read_only_when_the_button_is_pressed(make_fake, qtbot, monkeypatch, opened, obsidian_list):
    reads = []
    real = progress.obsidian_knows
    monkeypatch.setattr(progress, "obsidian_knows", lambda folder, *a, **k: reads.append(folder) or real(folder, *a, **k))
    window = make_fake()
    qtbot.wait(60)
    assert reads == []  # nothing at start, nothing while the window runs
    qtbot.mouseClick(window.obsidianButton, Qt.MouseButton.LeftButton)
    assert len(reads) == 1


# ---- the typed commands ------------------------------------------------------------------------------------------

def test_typed_remove_retry_clear_resolve_the_number_beside_the_link(make_fake, qtbot, fake):
    a = fake.seed("https://a.example/a", title="A")
    b = fake.seed("https://a.example/b", title="B")
    f1 = fake.seed_failed("https://a.example/f1", "download", "Gone.", title="F1")
    f2 = fake.seed_failed("https://a.example/f2", "transcribe", "Stopped.", title="F2", audio="C:/x.mp3")
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 2 and len(needs_rows(window)) == 2)
    add(window, qtbot, "remove 2")
    assert window.replyLine.text() == "› Removed: https://a.example/b. Paste it again to put it back."
    assert fake.calls[-1] == ("remove", b.id)
    add(window, qtbot, "remove 9")
    assert window.replyLine.text() == "› Nothing waiting at number 9."
    add(window, qtbot, "remove 3")  # number 3 is a failed link now: it is not waiting
    assert window.replyLine.text() == "› Nothing waiting at number 3."
    assert window.addBox.text() == ""
    wait_for(qtbot, lambda: [needs_texts(r)[0] for r in needs_rows(window)] == ["2", "3"])
    add(window, qtbot, "retry 3")
    assert window.replyLine.text() == "› Back in the line: F2. The kept audio is reused."
    assert fake.calls[-1] == ("retry", f2.id)
    add(window, qtbot, "retry 1")  # number 1 is waiting, not under Needs you
    assert window.replyLine.text() == "› Nothing under Needs you at number 1."
    add(window, qtbot, "CLEAR 3")  # F2 went back in the line (number 2), so F1 is number 3 now
    assert window.replyLine.text() == "› Cleared: F1. Paste the link again to bring it back."
    assert fake.calls[-1] == ("clear", f1.id)
    assert [i.id for i in fake.snapshot().waiting] == [a.id, f2.id]


def test_typed_remove_with_no_number_or_a_bad_one_is_refused(make_fake, qtbot, fake):
    fake.seed("https://a.example/a", title="A")
    window = make_fake()
    for text in ("remove", "remove 0", "remove x"):
        add(window, qtbot, text)
        assert window.replyLine.text() == "› Not added: type remove and the number shown beside the link."
        assert window.replyLine.property("kind") == "bad"
    assert [i.title for i in fake.snapshot().waiting] == ["A"]


def test_bare_retry_and_clear_give_the_all_replies(make_fake, qtbot, fake):
    fake.seed_failed("https://a.example/1", "download", "Gone.")
    fake.seed_failed("https://a.example/2", "download", "Gone.")
    window = make_fake()
    add(window, qtbot, "retry")
    assert window.replyLine.text() == "› Back in the line: 2 links."
    add(window, qtbot, "clear")
    assert window.replyLine.text() == "› Nothing needs you."


def test_already_under_needs_you_reply(make_fake, qtbot, fake):
    fake.seed("https://a.example/w1", title="W1")
    fake.seed("https://a.example/w2", title="W2")
    fake.seed_failed(LINK, "download", "Removed or private.", title="F1")
    window = make_fake()
    add(window, qtbot, LINK)
    assert window.replyLine.text() == "› Already under Needs you as number 3. Press its Retry to try again."
    assert window.replyLine.property("kind") == "plain"
    assert [i.url for i in fake.snapshot().waiting] == ["https://a.example/w1", "https://a.example/w2"]  # not put back
    assert [i.url for i in fake.snapshot().failed] == [LINK]


# ---- tag completions ------------------------------------------------------------------------------------------------

TAGS = ["automation", "n8n", "pandas", "python", "Pytorch", "t1", "t2", "t3", "t4", "t5", "t6", "t7", "t8", "t9", "t10"]


def popup_rows(window) -> list[str]:
    popup = window.tagCompleter.popup()
    model = popup.model()
    return [model.index(i, 0).data() for i in range(model.rowCount())] if popup.isVisible() else []


def type_text(window, qtbot, text):
    window.addBox.setFocus()
    window.addBox.clear()
    qtbot.keyClicks(window.addBox, text)


def test_tag_completions_offer_the_part_being_typed(make_fake, qtbot, fake):
    window = make_fake(tags=lambda: list(TAGS))
    type_text(window, qtbot, f"{LINK} py")
    wait_for(qtbot, lambda: popup_rows(window) == ["python", "Pytorch"])  # case-insensitive prefix, list order
    assert window.tagCompleter.popup().objectName() == "tagPopup"
    type_text(window, qtbot, f"{LINK} python, pa")  # after the last comma
    wait_for(qtbot, lambda: popup_rows(window) == ["pandas"])
    type_text(window, qtbot, f"{LINK}  N8")
    wait_for(qtbot, lambda: popup_rows(window) == ["n8n"])
    type_text(window, qtbot, f"{LINK} zzz")
    wait_for(qtbot, lambda: popup_rows(window) == [])  # nothing matches: no popup


def test_tag_completions_are_not_offered_while_the_link_is_typed(make_fake, qtbot):
    window = make_fake(tags=lambda: list(TAGS))
    type_text(window, qtbot, "https://example.com/py")  # no space yet: this is still the link
    qtbot.wait(80)
    assert popup_rows(window) == []
    type_text(window, qtbot, "py")
    qtbot.wait(80)
    assert popup_rows(window) == []
    type_text(window, qtbot, f"{LINK} ")  # nothing typed of the tag yet
    qtbot.wait(80)
    assert popup_rows(window) == []


def test_tag_completions_show_at_most_eight_rows(make_fake, qtbot):
    window = make_fake(tags=lambda: list(TAGS))
    type_text(window, qtbot, f"{LINK} t")
    wait_for(qtbot, lambda: len(popup_rows(window)) == 8)
    assert popup_rows(window) == ["t1", "t2", "t3", "t4", "t5", "t6", "t7", "t8"]


@pytest.mark.parametrize("key", [Qt.Key.Key_Return, Qt.Key.Key_Tab])
def test_enter_or_tab_accepts_the_chosen_tag_without_adding_the_link(make_fake, qtbot, fake, key):
    window = make_fake(tags=lambda: list(TAGS))
    type_text(window, qtbot, f"{LINK} python, pa")
    wait_for(qtbot, lambda: popup_rows(window) == ["pandas"])
    popup = window.tagCompleter.popup()
    qtbot.keyClick(popup, Qt.Key.Key_Down)
    qtbot.keyClick(popup, key)
    wait_for(qtbot, lambda: window.addBox.text() == f"{LINK} python, pandas")
    qtbot.wait(40)
    assert fake.snapshot().waiting == []  # accepting a tag is not adding the link
    assert not popup.isVisible()
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)  # now Enter adds it, tags as chosen
    assert [i.topic for i in fake.snapshot().waiting] == ["python, pandas"]


def test_tag_completions_are_styled_with_the_list_tokens(make_fake, qtbot, qapp):
    window = make_fake(tags=lambda: list(TAGS))
    t = theme.TOKENS["dark"]
    sheet = qapp.styleSheet()
    rules = re.findall(r"[^{}]*#tagPopup[^{}]*\{[^}]*\}", sheet)
    assert len(rules) >= 3  # the popup, its rows, the chosen row
    rule = " ".join(rules)
    for token in ("win", "text", "line", "sel", "accentText"):
        assert t[token] in rule, token
    assert window.tagCompleter.maxVisibleItems() == 8


def test_tags_are_read_once_and_a_new_filed_row_adds_its_tags(make_fake, qtbot, fake, wall):
    reads: list[int] = []

    def tags():
        reads.append(1)
        return ["alpha", "gamma"]

    fake.filed_rows.append(filed("First", tags=("alpha",), at=NOON - 300))
    window = make_fake(tags=tags)
    assert len(reads) == 1  # once, at open (the repo is not scanned again)
    qtbot.wait(120)
    wall.now = NOON + 180  # the age text moves on ("5m" to "8m"): nothing new
    qtbot.wait(120)
    assert len(reads) == 1
    type_text(window, qtbot, f"{LINK} be")
    qtbot.wait(60)
    assert popup_rows(window) == []  # "beta" is not known yet
    fake.filed_rows.insert(0, filed("Second", rel="tiktok/b.md", tags=("beta", "alpha", "Beta2"), at=NOON + 100))
    wait_for(qtbot, lambda: len(rows(window)) == 2)
    type_text(window, qtbot, f"{LINK} be")
    wait_for(qtbot, lambda: popup_rows(window) == ["Beta2", "beta"])  # case-insensitive, in the cached (sorted) order
    assert len(reads) == 1  # still once: the new row's tags were merged, not scanned for
    assert window._tags == sorted({"alpha", "gamma", "beta", "Beta2"})  # sorted, unique
    type_text(window, qtbot, f"{LINK} ga")
    wait_for(qtbot, lambda: popup_rows(window) == ["gamma"])  # what was read at open is still offered


def test_typed_number_means_the_link_drawn_with_it_even_if_the_line_moved(make_fake, qtbot, fake):
    """The worker takes the first waiting link after the redraw; Enter then must not hit the link that moved up."""
    a = fake.seed("https://a.example/a", title="A")
    fake.seed("https://a.example/b", title="B")
    c = fake.seed("https://a.example/c", title="C")
    f1 = fake.seed_failed("https://a.example/f1", "download", "Gone.", title="F1")
    f2 = fake.seed_failed("https://a.example/f2", "check", "Bad.", title="F2")
    window = make_fake(poll_ms=3_600_000)  # drawn once; the window will not redraw before Enter
    assert fake.next().id == a.id  # the worker takes A: live numbers B=1, C=2, F1=3, F2=4 (drawn 2, 3, 4, 5)
    add(window, qtbot, "remove 2")  # drawn as 2: B. Live, number 2 is C.
    assert window.replyLine.text() == "› Removed: https://a.example/b. Paste it again to put it back."
    assert [i.id for i in fake.snapshot().waiting] == [c.id]
    assert [n.id for n in fake.snapshot().failed] == [f1.id, f2.id]


def test_a_typed_number_under_needs_you_means_the_failed_link_drawn_with_it(make_fake, qtbot, fake):
    a = fake.seed("https://a.example/a", title="A")
    fake.seed("https://a.example/b", title="B")
    f1 = fake.seed_failed("https://a.example/f1", "download", "Gone.", title="F1")
    f2 = fake.seed_failed("https://a.example/f2", "transcribe", "Stopped.", title="F2", audio="C:/x.mp3")
    window = make_fake(poll_ms=3_600_000)  # drawn: A=1, B=2, F1=3, F2=4
    assert fake.next().id == a.id  # live: B=1, F1=2, F2=3
    add(window, qtbot, "retry 4")  # drawn as 4: F2 (and its kept audio). Live, number 4 is nothing.
    assert window.replyLine.text() == "› Back in the line: F2. The kept audio is reused."
    assert fake.calls == [("retry", f2.id)]
    assert [n.id for n in fake.snapshot().failed] == [f1.id]


def test_a_number_that_is_not_on_the_drawn_board_answers_nothing_there(make_fake, qtbot, fake):
    fake.seed("https://a.example/a", title="A")
    window = make_fake(poll_ms=3_600_000)
    fake.seed("https://a.example/late", title="Late")  # arrived after the redraw: not on screen, so not number 2
    add(window, qtbot, "remove 2")
    assert window.replyLine.text() == "› Nothing waiting at number 2."
    assert len(fake.snapshot().waiting) == 2
    add(window, qtbot, "retry 2")
    assert window.replyLine.text() == "› Nothing under Needs you at number 2."


def _typing_state(fake):
    """One waiting link and three failed: drawn numbers W=1, F1=2, F2=3, F3=4."""
    w = fake.seed("https://a.example/w", title="W")
    f1 = fake.seed_failed("https://a.example/f1", "download", "Gone.", title="F1")
    f2 = fake.seed_failed("https://a.example/f2", "download", "Gone.", title="F2")
    f3 = fake.seed_failed("https://a.example/f3", "download", "Gone.", title="F3")
    return w, f1, f2, f3


CHANGED = "› The list changed while you typed. Check the number and type it again."


def test_a_redraw_after_the_digit_refuses_the_command(make_fake, qtbot, fake):
    """`clear 3` typed against one board; a redraw moves a different link under 3 before Enter: nothing is cleared."""
    w, f1, f2, f3 = _typing_state(fake)
    window = make_fake()  # polls every 20 ms
    wait_for(qtbot, lambda: len(needs_rows(window)) == 3)
    window.addBox.setFocus()
    qtbot.keyClicks(window.addBox, "clear 3")  # on screen, 3 is the second failure
    assert fake.next().id == w.id  # the worker takes the waiting link: live numbers F1=1, F2=2, F3=3
    wait_for(qtbot, lambda: needs_texts(needs_rows(window)[0])[0] == "1")  # and the window redrew
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)
    assert window.replyLine.text() == CHANGED and window.replyLine.property("kind") == "plain"
    assert fake.calls == []  # neither F2 (typed against) nor F3 (number 3 now) was touched
    assert [i.id for i in fake.snapshot().failed] == [f1.id, f2.id, f3.id]
    assert window.addBox.text() == ""  # submitted: type it again


def test_a_redraw_before_the_digit_refuses_the_command_the_same_way(make_fake, qtbot, fake):
    w, f1, f2, f3 = _typing_state(fake)
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 3)
    window.addBox.setFocus()
    qtbot.keyClicks(window.addBox, "clear ")  # the board is taken at the first keystroke
    assert fake.next().id == w.id
    wait_for(qtbot, lambda: needs_texts(needs_rows(window)[0])[0] == "1")  # redrawn before the number is typed
    qtbot.keyClicks(window.addBox, "3")  # chosen from the new board: F3
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)
    assert window.replyLine.text() == CHANGED
    assert fake.calls == [] and [i.id for i in fake.snapshot().failed] == [f1.id, f2.id, f3.id]


def test_a_command_with_no_change_between_typing_and_enter_acts(make_fake, qtbot, fake):
    w, f1, f2, f3 = _typing_state(fake)
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 3)
    window.addBox.setFocus()
    qtbot.keyClicks(window.addBox, "clear 3")
    qtbot.wait(80)  # several polls, nothing new
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)
    assert fake.calls == [("clear", f2.id)]
    assert window.replyLine.text() == "› Cleared: F2. Paste the link again to bring it back."


def test_a_redraw_that_leaves_the_number_on_the_same_link_still_acts(make_fake, qtbot, fake):
    w, f1, f2, f3 = _typing_state(fake)
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 3)
    window.addBox.setFocus()
    qtbot.keyClicks(window.addBox, "remove 1")  # W
    fake.seed("https://a.example/x", title="X")  # another link joins the end of Waiting; Needs you numbers shift
    wait_for(qtbot, lambda: needs_texts(needs_rows(window)[0])[0] == "3")
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)  # number 1 is still W on both boards
    assert fake.calls == [("remove", w.id)]
    assert window.replyLine.text().startswith("› Removed: https://a.example/w.")


def test_a_number_on_only_one_of_the_boards_is_refused(make_fake, qtbot, fake):
    w, f1, f2, f3 = _typing_state(fake)
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 3)
    window.addBox.setFocus()
    qtbot.keyClicks(window.addBox, "clear 4")  # F3 is number 4 on the board it was typed on
    assert fake.next().id == w.id  # after the redraw there are only 3 numbers
    wait_for(qtbot, lambda: needs_texts(needs_rows(window)[0])[0] == "1")
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)
    assert window.replyLine.text() == CHANGED and fake.calls == []


def test_clearing_the_box_and_typing_again_takes_the_fresh_board(make_fake, qtbot, fake):
    w, f1, f2, f3 = _typing_state(fake)
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 3)
    window.addBox.setFocus()
    qtbot.keyClicks(window.addBox, "clear 3")
    assert fake.next().id == w.id
    wait_for(qtbot, lambda: needs_texts(needs_rows(window)[0])[0] == "1")
    window.addBox.clear()  # the typing board goes
    qtbot.keyClicks(window.addBox, "clear 3")  # a fresh one is taken: 3 is F3 now
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)
    assert fake.calls == [("clear", f3.id)]
    assert [i.id for i in fake.snapshot().failed] == [f1.id, f2.id]


def test_the_typing_board_is_dropped_when_the_command_is_submitted(make_fake, qtbot, fake):
    w, f1, f2, f3 = _typing_state(fake)
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 3)
    add(window, qtbot, "clear 3")  # F2, by the board it was typed on
    assert fake.calls == [("clear", f2.id)]
    assert fake.next().id == w.id  # from now on: F1=1, F3=2
    wait_for(qtbot, lambda: needs_texts(needs_rows(window)[0])[0] == "1")
    add(window, qtbot, "clear 2")  # a fresh typing: 2 is F3 on the new drawing
    assert fake.calls[-1] == ("clear", f3.id)


def test_a_pasted_command_is_refused_if_the_list_changed_before_enter(make_fake, qtbot, fake):
    w, f1, f2, f3 = _typing_state(fake)
    window = make_fake(poll_ms=3_600_000)
    window.addBox.setText("retry 2")  # a paste: the box goes from empty to holding text at once (2 is F1)
    assert fake.next().id == w.id
    window._poll()  # the window redraws before Enter: 2 is F2 now
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)
    assert window.replyLine.text() == CHANGED and fake.calls == []


# ---- notices -----------------------------------------------------------------------------------------------------

FFMPEG = Notice("ERROR", "check:ffmpeg", "It reads the sound out of each video.", "Check again", "check_again",
                title="FFmpeg is not installed", steps=("Install FFmpeg.", "Open Transcript Shelf again."), note=ERROR_NOTE)
DENO = Notice("WARN", "check:deno", "Deno is not installed. Other sites work as usual.", "Check again", "check_again",
              title="YouTube links may fail", steps=("Install Deno.",), note="Links still run.")
RECOVERED = Notice("INFO", "info:0", "Recovered one link.", "Dismiss", "dismiss")
SETTINGS = Notice("ERROR", "check:settings", "settings.env line 3 has an unknown name FOO", "Check again",
                  "check_again", title="The settings file has a problem", steps=("Fix line 3.",), note=ERROR_NOTE,
                  other_label="Open settings file", other="open_settings")
MON_2140 = time.mktime((2026, 11, 16, 21, 40, 0, 0, 0, -1))  # local time; 16 Nov 2026 is a Monday


def notice_frame(window, key) -> QFrame:
    found = [f for f in window.notices.findChildren(QFrame) if f.property("noticeKey") == key]
    assert len(found) == 1, key
    return found[0]


def notice_button(window, key, name) -> QPushButton:
    button = notice_frame(window, key).findChild(QPushButton, name)
    assert button is not None, (key, name)
    return button


def shown_keys(window) -> list[str]:
    """The notices' keys, top to bottom as they stand on screen."""
    QApplication.processEvents()  # let the layout place them first
    frames = [f for f in window.notices.findChildren(QFrame) if f.property("noticeKey")]
    return [f.property("noticeKey") for f in sorted(frames, key=lambda f: f.mapTo(window, QPoint(0, 0)).y())]


def test_notices_show_under_the_reply_line(make):
    window = make(notices=[RECOVERED, DENO, FFMPEG], blocked=True)
    assert window.notices.isVisible()
    assert shown_keys(window) == ["check:deno", "check:ffmpeg", "info:0"]  # boxes first, then the one-line rows
    ffmpeg = notice_frame(window, "check:ffmpeg")
    assert ffmpeg.objectName() == "notice" and ffmpeg.property("level") == "ERROR"  # the stacked form
    assert label(ffmpeg, "noticeTag").text() == "ERROR"
    assert label(ffmpeg, "noticeTitle").text() == "FFmpeg is not installed."
    assert label(ffmpeg, "noticeText").text() == "It reads the sound out of each video."
    assert label(ffmpeg, "noticeNote").text() == ERROR_NOTE
    assert notice_button(window, "check:ffmpeg", "noticeHow").text() == "How to fix"
    assert notice_button(window, "check:ffmpeg", "noticeFix").text() == "Check again"
    recovered = notice_frame(window, "info:0")
    assert recovered.objectName() == "noticeRow" and recovered.parent().objectName() == "noticeRows"
    assert label(recovered, "noticeTag").text() == "INFO" and label(recovered, "noticeText").text() == RECOVERED.text
    assert recovered.findChild(QLabel, "noticeTitle") is None or not recovered.findChild(QLabel, "noticeTitle").text()
    assert notice_button(window, "info:0", "noticeFix").text() == "Dismiss"
    assert recovered.findChild(QPushButton, "noticeHow") is None


def test_no_notices_leaves_no_gap(make):
    window = make()
    assert not window.notices.isVisible()


def test_how_to_fix_shows_the_steps_inside_the_notice(make, qtbot):
    window = make(notices=[FFMPEG], blocked=True)
    steps = label(notice_frame(window, "check:ffmpeg"), "noticeSteps")
    assert not steps.isVisible()
    qtbot.mouseClick(notice_button(window, "check:ffmpeg", "noticeHow"), Qt.MouseButton.LeftButton)
    assert steps.isVisible() and steps.text() == "1. Install FFmpeg.\n2. Open Transcript Shelf again."
    window._poll()  # the timer redraws: the notice is the same, so it stays open
    assert steps.isVisible()
    qtbot.mouseClick(notice_button(window, "check:ffmpeg", "noticeHow"), Qt.MouseButton.LeftButton)
    assert not steps.isVisible()


def test_check_again_clears_fixed_problem(make_fake, qtbot, fake):
    fake.seed("https://a/1")
    fake.seed("https://a/2")
    answers = [Recheck([FFMPEG], True, None), Recheck([], False, None)]
    window = make_fake(notices=[RECOVERED, FFMPEG], blocked=True, recheck=lambda: answers.pop(0))
    wait_for(qtbot, lambda: window.nowDetail.text() == "Waiting for the problem above to be fixed.")
    qtbot.mouseClick(notice_button(window, "check:ffmpeg", "noticeFix"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Still a problem; see the notice."
    assert shown_keys(window) == ["check:ffmpeg", "info:0"]
    qtbot.mouseClick(notice_button(window, "check:ffmpeg", "noticeFix"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Fixed. 2 waiting links start now."
    assert shown_keys(window) == ["info:0"]  # what is not checked again (a recovered link) stays until dismissed
    wait_for(qtbot, lambda: window.nowDetail.text() == "Idle.")


@pytest.mark.parametrize("waiting, words", [(0, "Fixed."), (1, "Fixed. 1 waiting link starts now.")])
def test_check_again_words(make_fake, qtbot, fake, waiting, words):
    for n in range(waiting):
        fake.seed(f"https://a/{n}")
    window = make_fake(notices=[FFMPEG], blocked=True, recheck=lambda: Recheck([], False, None))
    qtbot.mouseClick(notice_button(window, "check:ffmpeg", "noticeFix"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == f"› {words}"


def test_check_again_that_fixes_a_warning_only_says_fixed(make_fake, qtbot):
    window = make_fake(notices=[DENO], recheck=lambda: Recheck([], False, None))
    qtbot.mouseClick(notice_button(window, "check:deno", "noticeFix"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Fixed." and shown_keys(window) == []


def test_check_again_learns_the_repo_once_the_settings_read(make_fake, qtbot, repo, opened):
    known = {"tags": []}
    window = make_fake(notices=[SETTINGS], blocked=True, repo=None, recheck=lambda: Recheck([], False, repo),
                       tags=lambda: list(known["tags"]))
    window.resize(480, 720)
    wait_for(qtbot, lambda: window.listTabs.isVisible())
    qtbot.mouseClick(tab(window, "filedTab"), Qt.MouseButton.LeftButton)
    strip = window.findChild(QFrame, "filedHeaderStrip")
    assert not window.obsidianButton.isVisibleTo(window) and not strip.isVisible()
    known["tags"] = ["python"]  # the repo the settings now name has notes with tags
    qtbot.mouseClick(notice_button(window, "check:settings", "noticeFix"), Qt.MouseButton.LeftButton)
    assert window.obsidianButton.isVisible() and strip.isVisible()
    assert window._tags == ["python"]


def test_open_settings_file_opens_it_in_notepad_not_the_notes_opener(make_fake, qtbot, opened, tmp_path):
    window = make_fake(notices=[SETTINGS], blocked=True)
    in_notepad = []
    window._open_settings_file = in_notepad.append
    qtbot.mouseClick(notice_button(window, "check:settings", "noticeOther"), Qt.MouseButton.LeftButton)
    assert in_notepad == [tmp_path / "home" / "settings.env"] and opened == []


PROTECTION = Notice("ERROR", "check:repo:protection", "The folder cannot be written to.", "Check again", "check_again",
                    title="Windows is blocking the transcripts folder", steps=("Open it.", "Pick it."), note=ERROR_NOTE,
                    step_buttons=(("Open Windows Security", "open_windows_security"),
                                  ("Copy program location", "copy_program_location")))


def test_step_buttons_show_with_the_steps_and_send_their_action(make, qtbot):
    window = make(notices=[PROTECTION], blocked=True)
    frame = notice_frame(window, "check:repo:protection")
    open_button = notice_button(window, "check:repo:protection", "noticeStepButton0")
    copy_button = notice_button(window, "check:repo:protection", "noticeStepButton1")
    assert (open_button.text(), copy_button.text()) == ("Open Windows Security", "Copy program location")
    assert not open_button.isVisible() and not copy_button.isVisible()  # hidden with the steps
    qtbot.mouseClick(notice_button(window, "check:repo:protection", "noticeHow"), Qt.MouseButton.LeftButton)
    assert label(frame, "noticeSteps").isVisible() and open_button.isVisible() and copy_button.isVisible()
    sent = []
    window.notices.acted.connect(lambda notice, action: sent.append(action))
    window._open_windows_security = lambda: None  # (the actions themselves have their own tests below)
    window._program_location = lambda: None
    qtbot.mouseClick(open_button, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(copy_button, Qt.MouseButton.LeftButton)
    assert sent == ["open_windows_security", "copy_program_location"]


def test_open_windows_security_starts_it_and_says_so_when_it_cannot(make_fake, qtbot):
    window = make_fake(notices=[PROTECTION], blocked=True)
    started = []
    window._open_windows_security = lambda: started.append(True)
    qtbot.mouseClick(notice_button(window, "check:repo:protection", "noticeHow"), Qt.MouseButton.LeftButton)
    qtbot.mouseClick(notice_button(window, "check:repo:protection", "noticeStepButton0"), Qt.MouseButton.LeftButton)
    assert started == [True]

    def refused():
        raise OSError("no explorer")

    window._open_windows_security = refused
    qtbot.mouseClick(notice_button(window, "check:repo:protection", "noticeStepButton0"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Windows Security could not be opened. Open it from the Start menu."


def test_copy_program_location_puts_the_installed_programs_path_on_the_clipboard(make_fake, qtbot, tmp_path):
    window = make_fake(notices=[PROTECTION], blocked=True)
    program = tmp_path / "Programs" / "Transcript Shelf" / "TranscriptShelf.exe"
    window._program_location = lambda: program
    QApplication.clipboard().setText("before")
    qtbot.mouseClick(notice_button(window, "check:repo:protection", "noticeHow"), Qt.MouseButton.LeftButton)
    qtbot.mouseClick(notice_button(window, "check:repo:protection", "noticeStepButton1"), Qt.MouseButton.LeftButton)
    assert QApplication.clipboard().text() == str(program)
    assert window.replyLine.text() == "› Copied. In Browse all apps, paste it into the File name box."
    window._program_location = lambda: None  # run from the source: there is no installed program to allow
    QApplication.clipboard().setText("before")
    qtbot.mouseClick(notice_button(window, "check:repo:protection", "noticeStepButton1"), Qt.MouseButton.LeftButton)
    assert QApplication.clipboard().text() == "before"
    assert window.replyLine.text() == "› Only the installed Transcript Shelf has a program location to copy."


def test_dismiss_clears_the_notice(make_fake, qtbot):
    window = make_fake(notices=[RECOVERED])
    qtbot.mouseClick(notice_button(window, "info:0", "noticeFix"), Qt.MouseButton.LeftButton)
    assert shown_keys(window) == [] and not window.notices.isVisible()
    assert window.replyLine.text() == "› Dismissed."


def test_notices_never_move_add_box(make_fake, qtbot, box):
    window = make_fake()
    wait_for(qtbot, lambda: window.nowDetail.text() == "Idle.")
    QApplication.processEvents()
    add_at = window.addBox.mapTo(window, QPoint(0, 0))
    now_at = window.nowPanel.mapTo(window, QPoint(0, 0))
    window.show_reply(Reply("plain", "a reply"))
    window.notices.set("check:ffmpeg", FFMPEG)
    box.set_backup(BackupState("pending", notes=3))
    box.reply(Reply("plain", "x"))
    wait_for(qtbot, lambda: "backup" in shown_keys(window))
    QApplication.processEvents()
    assert window.addBox.mapTo(window, QPoint(0, 0)) == add_at
    assert window.nowPanel.mapTo(window, QPoint(0, 0)).y() > now_at.y()  # the notices push Now and the lists down
    reply_bottom = window.replyRow.mapTo(window, QPoint(0, window.replyRow.height())).y()
    assert window.notices.mapTo(window, QPoint(0, 0)).y() >= reply_bottom  # under the reply line


def test_backup_states_become_notices_with_try_now(make_fake, qtbot, box):
    window = make_fake()
    box.set_backup(BackupState("pending", notes=3))
    wait_for(qtbot, lambda: "backup" in shown_keys(window))
    row = notice_frame(window, "backup")
    assert row.objectName() == "noticeRow" and row.property("level") == "WARN"
    assert label(row, "noticeTitle").text() == "Backup pending."
    assert label(row, "noticeText").text() == "3 notes wait. Can't reach GitHub; trying again after the next batch."
    qtbot.mouseClick(notice_button(window, "backup", "noticeFix"), Qt.MouseButton.LeftButton)
    assert box.take_backup_request() is True
    assert window.replyLine.text() == "› Trying the backup now."
    box.set(Progress("download", 1000.0, None))  # a link is running: the try waits for the line to empty
    wait_for(qtbot, lambda: window.nowChips.isVisible())
    qtbot.mouseClick(notice_button(window, "backup", "noticeFix"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› The backup is tried once the line empties."
    box.set_backup(BackupState("up_to_date"))
    wait_for(qtbot, lambda: "backup" not in shown_keys(window))
    assert window.findChild(QFrame, "sinceBackup").findChild(QLabel, "chipWord").text() == "Backed up"


def test_backup_paused_during_merge(make_fake, qtbot, box, repo):
    window = make_fake()
    box.set_backup(BackupState("paused", reason="merge"))
    wait_for(qtbot, lambda: "backup" in shown_keys(window))
    frame = notice_frame(window, "backup")
    assert frame.objectName() == "notice"  # How to fix and Check again: the stacked form
    assert label(frame, "noticeTitle").text() == "Backup paused."
    assert notice_button(window, "backup", "noticeFix").text() == "Check again"
    assert str(repo) in label(frame, "noticeSteps").text()
    assert window.findChild(QFrame, "sinceBackup").findChild(QLabel, "chipWord").text() == "Backup paused"


def test_a_branch_name_in_the_pause_notice_is_plain_text(make_fake, qtbot, box):
    window = make_fake()
    box.set_backup(BackupState("paused", reason="branch", detail=HOSTILE))
    wait_for(qtbot, lambda: "backup" in shown_keys(window))
    text = label(notice_frame(window, "backup"), "noticeText")
    assert text.textFormat() == Qt.TextFormat.PlainText and HOSTILE in text.text()


def test_unstoppable_run_is_an_error_notice(make_fake, qtbot, box):
    window = make_fake(last_open=LastOpen(MON_2140, "cleanly", NOON))
    progress.failed_reporter(box)("https://a/1", "download", download_unstoppable())
    wait_for(qtbot, lambda: "stuck" in shown_keys(window))
    frame = notice_frame(window, "stuck")
    assert frame.property("level") == "ERROR" and label(frame, "noticeTitle").text() == "Stuck run."
    assert label(frame, "noticeText").text() == ("The stuck run could not be stopped. Close this window and open it "
                                                 "again; if links still fail, restart the laptop.")
    assert chip(window, "sinceNeedYou") == ("1", "need you")  # an error notice needs you too
    qtbot.mouseClick(notice_button(window, "stuck", "noticeFix"), Qt.MouseButton.LeftButton)
    assert "stuck" not in shown_keys(window) and window.replyLine.text() == "› Dismissed."
    wait_for(qtbot, lambda: chip(window, "sinceNeedYou") == ("0", "need you"))


def download_unstoppable() -> str:
    from transcript_shelf import download
    return download.UNSTOPPABLE_MESSAGE


# ---- what happened since the window was last opened ---------------------------------------------------------------

def chip(window, name) -> tuple[str, str]:
    found = window.findChild(QFrame, name)
    assert found is not None, name
    return found.findChild(QLabel, "chipNumber").text(), found.findChild(QLabel, "chipWord").text()


def test_since_chips_in_the_heading(make_fake, qtbot, fake, box):
    fake.seed("https://a/1")
    fake.seed("https://a/2")
    fake.seed_failed("https://a/3", "download", "Gone.")
    fake.filed_rows += [filed(at=MON_2140 - 60, rel="old.md"), filed(at=NOON - 60, rel="new.md")]
    window = make_fake(last_open=LastOpen(MON_2140, "cleanly", NOON))
    box.set_backup(BackupState("after_line"))
    backup = window.findChild(QFrame, "sinceBackup")
    wait_for(qtbot, lambda: backup.findChild(QLabel, "chipWord").text() == "Backup after the line")
    assert chip(window, "sinceWaiting") == ("2", "waiting")
    assert window.findChild(QFrame, "sincePhone") is None or not window.findChild(QFrame, "sincePhone").isVisible()
    assert chip(window, "sinceFiled") == ("1", "filed")
    assert chip(window, "sinceNeedYou") == ("1", "need you")
    assert window.findChild(QFrame, "sinceNeedYou").property("tone") == "danger"
    assert window.sinceChips.toolTip() == "Since you last opened it (Mon 21:40)"
    assert backup.toolTip() == "Backup goes out when the line empties" and backup.property("mark") == "clock"
    heading = window.findChild(QFrame, "heading")
    assert window.sinceChips.parent() is heading and window.sinceChips.isVisible()
    assert window.sinceChips.mapTo(heading, QPoint(0, 0)).x() > window.addButton.mapTo(heading, QPoint(0, 0)).x()
    fake.done(fake.next().id, filed(at=NOON + 1, rel="newest.md"))  # a link files: the count grows
    wait_for(qtbot, lambda: chip(window, "sinceFiled") == ("2", "filed"))
    assert chip(window, "sinceWaiting") == ("1", "waiting")


def test_since_after_an_unexpected_close(make_fake, qtbot):
    window = make_fake(last_open=LastOpen(MON_2140, "unexpectedly", NOON))
    assert window.sinceChips.toolTip() == "Since you last opened it (Mon 21:40 · closed unexpectedly)"


def test_no_backup_chip_before_the_worker_says(make_fake, qtbot):
    window = make_fake()
    assert not window.findChild(QFrame, "sinceBackup").isVisibleTo(window)


def test_a_normal_close_marks_a_clean_close(make, qtbot, line):
    window = make()
    window.close()
    assert line.meta_get("closed_cleanly") == "1"


# ---- the narrow window ------------------------------------------------------------------------------------------

def tab(window, name) -> QPushButton:
    found = window.findChild(QPushButton, name)
    assert found is not None, name
    return found


def test_narrow_layout_tabs(make_fake, qtbot, fake, box):
    fake.seed("https://a/1")
    fake.seed("https://a/2")
    fake.seed_failed("https://a/3", "download", "Gone.")
    fake.filed_rows.append(filed())
    window = make_fake(last_open=LastOpen(MON_2140, "cleanly", NOON))
    box.set_backup(BackupState("up_to_date"))
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1 and len(rows(window)) == 1
             and label(window, "sinceBackupText").text() == "Backup up to date")
    assert not window.listTabs.isVisible() and window.waitingBox.isVisible() and window.needsBox.isVisible()
    window.resize(480, 720)
    wait_for(qtbot, lambda: window.listTabs.isVisible())
    assert [tab(window, n).text() for n in ("needsTab", "waitingTab", "filedTab")] == [
        "NEEDS YOU 1", "WAITING 2", "FILED 1"]
    assert tab(window, "needsTab").property("selected") == "true" and tab(window, "needsTab").property("tone") == "danger"
    assert window.needsBox.isVisible() and not window.waitingBox.isVisible() and not window.filedBox.isVisible()
    assert not window.needsHeader.text()  # the count is in the tab
    assert not window.sinceChips.isVisible() and window.sinceLine.isVisible()
    assert label(window, "sinceLead").text() == "SINCE Mon 21:40"
    assert label(window, "sinceNeed").text() == "1 needs you"
    assert label(window, "sinceRest").text() == "· 2 waiting · 1 filed"
    assert label(window, "sinceBackupText").text() == "Backup up to date"
    qtbot.mouseClick(tab(window, "waitingTab"), Qt.MouseButton.LeftButton)
    assert window.waitingBox.isVisible() and not window.needsBox.isVisible()
    assert tab(window, "waitingTab").property("selected") == "true" and tab(window, "needsTab").property("selected") == "false"
    window.resize(1040, 760)
    wait_for(qtbot, lambda: not window.listTabs.isVisible())
    assert window.waitingBox.isVisible() and window.needsBox.isVisible() and window.filedBox.isVisible()
    assert window.sinceChips.isVisible() and not window.sinceLine.isVisible()
    assert window.needsHeader.text() == "NEEDS YOU 1"


def test_the_narrow_counts_line_keeps_the_longest_backup_sentence_inside_the_window(make_fake, qtbot, box):
    window = make_fake(last_open=LastOpen(MON_2140, "unexpectedly", NOON))
    window.resize(400, 720)
    box.set_backup(BackupState("paused", reason="branch", detail="scratch"))
    sentence = label(window, "sinceBackupText")
    wait_for(qtbot, lambda: window.sinceLine.isVisible() and "back on main" in sentence.text())
    QApplication.processEvents()
    inside = window.sinceLine.contentsRect().adjusted(12, 6, -12, -6)
    for each in ("sinceLead", "sinceNeed", "sinceRest", "sinceBackupText"):
        shown = label(window, each).geometry()
        assert shown.left() >= inside.left() and shown.right() <= inside.right() + 1, each
    # The whole sentence shows: on one line when it fits, else wrapped onto more lines (and the line grows to hold it).
    natural = sentence.fontMetrics().horizontalAdvance(sentence.text())
    assert sentence.width() >= natural or sentence.height() > sentence.fontMetrics().height()
    assert sentence.geometry().bottom() <= window.sinceLine.height()


def test_the_flow_line_wraps_a_label_too_long_for_it(qtbot):
    from transcript_shelf.window import _FlowLayout

    host = QWidget()
    qtbot.addWidget(host)
    flow = _FlowLayout(host)
    long = QLabel("Backup paused: nothing is committed until the repo is back on main")
    long.setWordWrap(True)
    flow.addWidget(long)
    one_line = long.fontMetrics().height()
    item = flow.itemAt(0)
    assert flow._size(item, 10_000).height() == max(long.heightForWidth(flow._size(item, 10_000).width()), one_line)
    narrow = flow._size(item, 120)
    assert narrow.width() == 120 and narrow.height() > one_line  # held to the line's width, on several lines


def test_narrow_retry_all_strip_only_with_two_failures(make_fake, qtbot, fake):
    fake.seed_failed("https://a/1", "download", "Gone.")
    window = make_fake()
    window.resize(480, 720)
    wait_for(qtbot, lambda: window.listTabs.isVisible() and len(needs_rows(window)) == 1)
    strip = window.findChild(QFrame, "needsHeaderStrip")
    assert not strip.isVisible()
    fake.seed_failed("https://a/2", "download", "Gone.")
    wait_for(qtbot, lambda: len(needs_rows(window)) == 2)
    assert strip.isVisible() and window.retryAllButton.isVisible() and window.clearAllButton.isVisible()
    assert not window.waitingBox.findChild(QFrame, "waitingHeaderStrip").isVisible()


def test_narrow_now_is_short(make_fake, qtbot, box):
    window = make_fake()
    window.resize(480, 720)
    box.set(Progress("transcribe", 1000.0, 100, at=50.0, of=100.0))
    box.set_info("A talk", "youtube")
    wait_for(qtbot, lambda: label(window, "nowLabel").text() == "NOW · TRANSCRIBE")
    assert not window.nowChips.isVisible() and not window.nowSite.isVisible()
    assert window.nowTitle.isVisible() and window.nowBar.isVisible()
    assert window.nowElapsed.text() == "50%" and not window.nowDetail.isVisible()
    window.resize(1040, 760)
    wait_for(qtbot, lambda: label(window, "nowLabel").text() == "NOW")
    assert window.nowChips.isVisible() and window.nowDetail.isVisible()


# ---- outside text ------------------------------------------------------------------------------------------------

def test_outside_text_shown_as_plain_text(make_fake, qtbot, box, fake):
    window_notice = [Notice("ERROR", "check:x", HOSTILE, "Check again", "check_again", note=ERROR_NOTE)]
    note = Path("C:/notes/a.md")
    fake.seed(HOSTILE + "/w", HOSTILE, title=HOSTILE, platform="tiktok")
    fake.seed_failed(HOSTILE + "/f", "download", HOSTILE, title=HOSTILE)
    fake.filed_rows.append(filed(HOSTILE, "tiktok", (HOSTILE,), rel=str(note)))
    window = make_fake(notices=window_notice)
    box.set(Progress("download", 1000.0, None))
    box.set_info(HOSTILE, "tiktok")
    box.reply(Reply("plain", f"Already filed: {HOSTILE} (TikTok)", note))
    wait_for(qtbot, lambda: window.nowTitle.text() == HOSTILE and len(rows(window)) == 1)
    wait_for(qtbot, lambda: window.replyLine.isVisible() and len(waiting_rows(window)) == 1)
    assert window.nowTitle.text() == HOSTILE
    assert window.replyLine.text() == f"› Already filed: {HOSTILE} (TikTok)"
    assert row_texts(rows(window)[0])[0] == HOSTILE
    assert row_texts(rows(window)[0])[1] == f"TikTok · {HOSTILE}"
    assert waiting_texts(waiting_rows(window)[0])[1] == HOSTILE
    assert needs_texts(needs_rows(window)[0])[1] == HOSTILE and needs_texts(needs_rows(window)[0])[4] == HOSTILE
    assert label(window.notices, "noticeText").text() == HOSTILE
    labels = window.findChildren(QLabel)
    assert len(labels) >= 30  # a real count: the loop below must have labels to look at
    for each in labels:
        assert each.textFormat() == Qt.TextFormat.PlainText, (each.objectName(), each.text())
    for each in window.findChildren(QAbstractButton):  # buttons draw their text as given; none carries outside text
        assert "<" not in each.text() and each.text() not in (HOSTILE,)
    # The tooltips show the same characters: as a rich-text tooltip they read back as the text itself.
    # The heading's counts carry the tool's own sentences (since when, the backup's state) as tooltips: no outside
    # text reaches them, so they are left out of the check that a tooltip repeats a label.
    # The gear's tooltip ("Settings") is the tool's own word for an icon-only button, so it is left out too.
    own = {"sinceChips", "sinceBackup", "gearButton"}
    tipped = [w for w in window.findChildren(QWidget) if w.toolTip() and w.objectName() not in own]
    assert len(tipped) >= 9  # now title, reply line, and the title or sub line of each new row at least
    names = {w.objectName() for w in tipped}
    assert {"rowTitle", "rowSub", "rowSite", "rowReason", "filedTitle", "filedMeta"} <= names
    texts = {w.toolTip() for w in tipped}
    assert any("&lt;b&gt;x&lt;/b&gt;" in t for t in texts)
    shown = {each.text() for each in labels}
    for text in texts:
        assert "<b>" not in text and "<img" not in text
        document = QTextDocument()
        document.setHtml(text)
        read_back = document.toPlainText()
        assert read_back in shown or "› " + read_back in shown, read_back  # a tooltip repeats a label's characters


def test_tip_keeps_the_characters(qtbot):
    widget = QLabel("x")
    qtbot.addWidget(widget)
    for text in (HOSTILE, "a  b\nc", "&amp; <script>alert(1)</script>", "plain"):
        ui.tip(widget, text)
        assert widget.toolTip() == "<p style='white-space:pre-wrap'>" + html.escape(text) + "</p>"
        document = QTextDocument()
        document.setHtml(widget.toolTip())
        assert document.toPlainText() == text


def test_plain_sets_plain_text_on_labels_fields_and_buttons(qtbot):
    label_ = QLabel()
    label_.setTextFormat(Qt.TextFormat.RichText)
    field = QLineEdit()
    button_ = QPushButton()
    for widget in (label_, field, button_):
        qtbot.addWidget(widget)
        ui.plain(widget, HOSTILE)
        assert widget.text() == HOSTILE
    assert label_.textFormat() == Qt.TextFormat.PlainText


# ---- hover, focus and colour ---------------------------------------------------------------------------------------

def test_outlined_buttons_turn_their_border_to_the_text_colour_on_hover(make_fake, qtbot, fake, qapp):
    fake.seed("https://a.example/1", title="One")
    fake.seed_failed("https://a.example/f", "download", "Gone.", title="F")
    fake.filed_rows.append(filed("Done"))
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 1 and len(needs_rows(window)) == 1 and len(rows(window)) == 1)
    outlined = [button(waiting_rows(window)[0], "removeButton"), button(needs_rows(window)[0], "retryButton"),
                button(needs_rows(window)[0], "dropFileButton"), button(needs_rows(window)[0], "clearButton"),
                button(rows(window)[0], "openNoteButton"), window.replyButton]
    assert all(b.property("role") == "outlined" for b in outlined)
    sheet = qapp.styleSheet()
    text = theme.TOKENS["dark"]["text"]
    accent_text = theme.TOKENS["dark"]["accentText"]
    hover = sheet[sheet.index('QPushButton[role="outlined"]:hover'):]
    hover = hover[:hover.index("}")]
    assert f"border: 1px solid {text}" in hover
    focus = sheet[sheet.index('QPushButton[role="outlined"][keyFocus="true"]:focus'):]
    focus = focus[:focus.index("}")]
    assert f"border: 1px solid {accent_text}" in focus  # keyboard focus keeps the amber text border
    assert sheet.index('QPushButton[role="outlined"][keyFocus="true"]:focus') > sheet.index('QPushButton[role="outlined"]:hover')


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_state_colours_of_the_new_parts_are_readable(mode):
    """A pair for every part of the new lists that shows a word or a state, measured as drawn (these are opaque
    colours, nothing translucent): text 4.5:1; the border that shows hover or keyboard focus 3:1."""
    def luminance(hex_colour):
        channels = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    def contrast(a, b):
        high, low = sorted((luminance(a), luminance(b)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    t = theme.TOKENS[mode]
    words = [("danger", "win"),         # the number and reason of a failed row, and the step tag
             ("danger", "panel"),       # NEEDS YOU {n} in its header strip
             ("muted", "win"),          # the sub line, the site, the empty words, a waiting number
             ("muted", "panel"),        # WAITING and FILED TODAY headers
             ("text", "win"),           # a title, Remove, Clear, Open note
             ("text", "panel"),         # Clear all
             ("accentText", "win"),     # Retry
             ("accentText", "panel")]   # Retry all, Open in Obsidian
    states = [("text", "win"),          # an outlined button's border on hover
              ("accentText", "win"),    # an outlined button's border with keyboard focus
              ("accentText", "panel")]  # a header link-button with keyboard focus
    assert len(words) == 8 and len(states) == 3  # the lists above are what was checked
    assert {p: round(contrast(t[p[0]], t[p[1]]), 2) for p in words if contrast(t[p[0]], t[p[1]]) < 4.5} == {}
    assert {p: round(contrast(t[p[0]], t[p[1]]), 2) for p in states if contrast(t[p[0]], t[p[1]]) < 3} == {}
    # The checker itself fires on a failing pair (the dark muted text on the light window colour).
    assert contrast(theme.TOKENS["dark"]["muted"], theme.TOKENS["light"]["win"]) < 4.5


# ---- the worker never touches a widget -------------------------------------------------------------------------

def test_worker_never_touches_widgets(make, qtbot, box, line, monkeypatch):
    from transcript_shelf.line import FiledNote  # the logic half's name

    main_thread = threading.get_ident()
    window = make()
    off_main: list[str] = []

    def guard(cls, name):
        original = getattr(cls, name)

        def wrapper(self, *args, **kwargs):
            if threading.get_ident() != main_thread:
                off_main.append(f"{cls.__name__}.{name}")
            return original(self, *args, **kwargs)
        monkeypatch.setattr(cls, name, wrapper)

    for cls, names in (
        (QWidget, ("show", "hide", "setVisible", "update", "repaint", "setStyleSheet", "setToolTip", "setEnabled",
                   "resize", "raise_", "setMinimumHeight")),
        (QLabel, ("setText", "setTextFormat", "setPixmap")),
        (QLineEdit, ("setText", "clear", "setPlaceholderText")),
        (QAbstractButton, ("setText",)),
    ):
        for name in names:
            guard(cls, name)

    # The guard must fire: a widget touched from another thread is recorded (so the check below can fail).
    probe = threading.Thread(target=lambda: window.addBox.setText("probe"))
    probe.start()
    probe.join()
    assert "QLineEdit.setText" in off_main
    off_main.clear()
    window.addBox.clear()
    assert off_main == []  # on the main thread nothing is recorded

    seen: dict[str, object] = {}
    failures: list[BaseException] = []

    def worker():  # what the real worker does: only the ProgressBox and the line
        seen["thread"] = threading.get_ident()
        try:
            line.add(LINK, "python")
            item = line.next()
            box.set(Progress("download", 1000.0, None))
            box.set_info("A title", "tiktok")
            box.set_bytes(2_000_000)
            box.set(Progress("transcribe", 1005.0, 886))
            box.set_progress(570, 886)
            box.say("working")
            box.reply(Reply("ok", "Filed: A title (TikTok)", Path("C:/notes/a.md")))
            line.done(item.id, FiledNote("tiktok/a.md", "A title", "tiktok", ("python",), NOON))
        except BaseException as error:  # a failure in the thread must fail the test, not vanish
            failures.append(error)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(timeout=10)
    assert not thread.is_alive()
    assert not failures
    assert seen["thread"] != main_thread  # it really ran off the main thread
    wait_for(qtbot, lambda: window.nowPercent.text() == "64%")  # and the window shows what it did
    wait_for(qtbot, lambda: window.replyButton.isVisible() and len(rows(window)) == 1)
    assert window.nowTitle.text() == "A title"
    assert window.replyLine.text() == "› Filed: A title (TikTok)"
    assert off_main == []


# ---- the real line (needs the logic half's code: expected to fail in the window half's folder until the join) --------

def test_board_draws_from_real_line(make, qtbot, line, wall, opened, repo):
    from transcript_shelf.line import FiledNote

    line.add("https://www.tiktok.com/@a/video/1", "python")
    line.add("https://www.youtube.com/watch?v=two", "")
    line.add("https://www.instagram.com/reel/three", "data, n8n")
    line.add("https://example.com/four", "")
    line.add("https://example.com/five", "")
    done_item = line.next()
    line.done(done_item.id, FiledNote("tiktok/2026-11-19-one.md", "One", "tiktok", ("python",), NOON - 120))
    failed_item = line.next()
    line.fail(failed_item.id, "download", "Removed or private.")
    window = make()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 3 and len(needs_rows(window)) == 1 and len(rows(window)) == 1)
    assert window.waitingHeader.text() == "WAITING 3" and window.needsHeader.text() == "NEEDS YOU 1"
    assert [waiting_texts(r)[0] for r in waiting_rows(window)] == ["1", "2", "3"]
    assert waiting_texts(waiting_rows(window)[0]) == ["1", "instagram.com/reel/three", "Instagram · data, n8n"]
    assert waiting_texts(waiting_rows(window)[1]) == ["2", "example.com/four", "Other site"]
    assert needs_texts(needs_rows(window)[0]) == [
        "4", "youtube.com/watch?v=two", "YouTube", "DOWNLOAD", "Removed or private."]
    assert row_texts(rows(window)[0]) == ["One", "TikTok · python", "2m"]
    qtbot.mouseClick(button(waiting_rows(window)[1], "removeButton"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Removed: https://example.com/four. Paste it again to put it back."
    qtbot.mouseClick(button(needs_rows(window)[0], "retryButton"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Back in the line: youtube.com/watch?v=two"
    qtbot.mouseClick(button(rows(window)[0], "openNoteButton"), Qt.MouseButton.LeftButton)
    assert opened == [repo / "tiktok/2026-11-19-one.md"]
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 3 and needs_rows(window) == [])


# ---- screenshots of the board, both themes (grabbed from the widget, never the real screen) ------------------------

def _fill_board(fake: FakeLine) -> None:
    fake.seed("https://www.tiktok.com/@maker/video/7001", "python, data", title="How I built a nightly backup job")
    fake.seed("https://www.youtube.com/watch?v=abc123", "", title="A long talk about automating a small business")
    fake.seed("https://www.instagram.com/reel/C8login", "n8n")
    fake.seed("https://example.com/some/very/long/path/that/goes/on/and/on/and/on/video.mp4?x=1", "")
    fake.seed("https://x.com/someone/status/1234567890", "writing, video-editing")
    fake.seed_failed("https://www.instagram.com/reel/C8login2", "download", "Needs a login.")
    fake.seed_failed("https://www.youtube.com/watch?v=zzz", "transcribe",
                     "No new text for 10 minutes, so the run was stopped. The audio is kept.",
                     title="A talk that stalled", platform="youtube", audio="C:/runs/x/a.mp3")
    fake.seed_failed("https://x.com/someone/status/99", "details", "This X post can't be read (deleted, protected, "
                     "or X refused).", platform="x")
    for index, (title, platform, tags, minutes) in enumerate([
            ("Error handling in n8n workflows", "youtube", ("n8n", "automation"), 4),
            ("Why my wiki is a git repo", "tiktok", ("notes",), 38),
            ("Pandas in ten minutes", "youtube", ("python", "data"), 95),
            ("A very long title that does not fit in the narrow column and has to be cut at the end", "other", (), 130),
    ]):
        fake.filed_rows.append(filed(title, platform, tags, rel=f"{platform}/note-{index}.md", at=NOON - minutes * 60))


SHOT_CASES = {
    "filled": lambda fake: _fill_board(fake),
    "all-empty": lambda fake: None,
    "waiting-empty": lambda fake: (_fill_board(fake), [fake.remove(i.id) for i in fake.snapshot().waiting]),
    "needs-empty": lambda fake: (_fill_board(fake), fake.clear_failed()),
    "filed-empty": lambda fake: (_fill_board(fake), fake.filed_rows.clear()),
}


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_board_screenshots_in_both_themes(qtbot, qapp, tmp_path, box, clock, wall, mode):
    """Grab the window's own widget (``QWidget.grab``) in each state. Into ``T7_SHOTS`` when that names a folder,
    else into the test's own folder. Each picture must really show the window: not blank, and the themes differ."""
    folder = Path(os.environ["T7_SHOTS"]) if os.environ.get("T7_SHOTS") else tmp_path
    folder.mkdir(parents=True, exist_ok=True)
    theme.apply(qapp, mode)
    brightness = {}
    for name, fill in SHOT_CASES.items():
        fake = FakeLine()
        fill(fake)
        window = MainWindow(fake, ProgressBox(), [], False, lambda target: None, tmp_path / "home",
                            tmp_path / "transcripts", lambda: ["python"], clock=clock, wall=wall, poll_ms=3_600_000)
        qtbot.addWidget(window)
        window.show()
        window.resize(1040, 760)
        QApplication.processEvents()
        window.show_reply(Reply("plain", "Added as number 3, tags: python. Its title shows once the download starts."))
        QApplication.processEvents()
        image = window.grab().toImage()
        path = folder / f"board-{mode}-{name}.png"
        assert image.save(str(path)), path
        assert path.stat().st_size > 5000
        assert image.width() == 1040 and image.height() == 760
        colours = {image.pixelColor(x, y).name() for x in range(0, 1040, 13) for y in range(0, 760, 13)}
        assert len(colours) >= 6, (mode, name)
        brightness[name] = image.pixelColor(2, 400).lightness()
        window.close()
    t = theme.TOKENS[mode]
    assert {n: b for n, b in brightness.items()} == {n: brightness["filled"] for n in SHOT_CASES}  # one window colour
    from PySide6.QtGui import QColor
    assert abs(brightness["filled"] - QColor(t["win"]).lightness()) <= 2  # the body is the theme's window colour
# ---- Now, on the written-post route ------------------------------------------------------------------------------

POST_DETAIL = "saving the post's words"


def chip_names(window):
    return [chip.text() for chip in window.nowChips.findChildren(QLabel)]


def test_now_on_the_post_route_shows_get_post_and_file(make, qtbot, box, clock):
    window = make()
    assert chip_names(window) == ["DOWNLOAD", "TRANSCRIBE", "FILE"]
    box.set(Progress("details", 1000.0, None, route="post"))
    box.set_info("X post", "x")
    clock.now = 1003.0
    wait_for(qtbot, lambda: window.nowElapsed.text() == "get post · 0:03")
    assert chip_names(window) == ["GET POST", "FILE"]
    assert [label(window, f"chip{i}").text() for i in range(2)] == ["GET POST", "FILE"]
    assert window.findChild(QLabel, "chip2") is None
    assert [label(window, f"chip{i}").property("state") for i in range(2)] == ["active", "waiting"]
    assert window.nowDetail.text() == POST_DETAIL
    assert (window.nowSite.text(), window.nowTitle.text()) == ("X", "X post")
    assert window.nowChips.isVisible() and not window.nowBar.isVisible() and not window.nowPercent.isVisible()

    box.set(Progress("check", 1005.0, None, route="post"))
    clock.now = 1006.0
    wait_for(qtbot, lambda: window.nowElapsed.text() == "file · 0:01")
    assert [label(window, f"chip{i}").property("state") for i in range(2)] == ["done", "active"]
    assert window.nowDetail.text() == POST_DETAIL and not window.nowBar.isVisible()

    box.set(None)
    wait_for(qtbot, lambda: window.nowDetail.text() == "Idle.")
    assert not window.nowChips.isVisible()


def test_the_chip_row_is_rebuilt_only_when_the_names_change(make, qtbot, box, clock):
    window = make()
    first = label(window, "chip0")
    box.set(Progress("download", 1000.0, None))
    wait_for(qtbot, lambda: window.nowElapsed.text() == "download · 0:00")
    assert label(window, "chip0") is first  # the video route keeps the chips it was built with
    box.set(Progress("details", 1000.0, None, route="post"))
    wait_for(qtbot, lambda: chip_names(window) == ["GET POST", "FILE"])
    post_chip = label(window, "chip0")
    assert post_chip is not first
    box.set(Progress("write", 1000.0, None, route="post"))
    wait_for(qtbot, lambda: window.nowElapsed.text() == "file · 0:00")
    assert label(window, "chip0") is post_chip  # a step on the same route keeps its chips
    box.set(None)  # idle changes nothing: the chips are hidden anyway
    wait_for(qtbot, lambda: window.nowDetail.text() == "Idle.")
    assert label(window, "chip0") is post_chip
    box.set(Progress("download", 1000.0, None))
    wait_for(qtbot, lambda: chip_names(window) == ["DOWNLOAD", "TRANSCRIBE", "FILE"])
    assert [label(window, f"chip{i}").property("state") for i in range(3)] == ["active", "waiting", "waiting"]


def test_a_rebuilt_chip_row_leaves_no_old_chip_behind(make, qtbot, box):
    window = make()
    for _ in range(3):
        box.set(Progress("details", 1000.0, None, route="post"))
        wait_for(qtbot, lambda: chip_names(window) == ["GET POST", "FILE"])
        box.set(Progress("download", 1000.0, None))
        wait_for(qtbot, lambda: chip_names(window) == ["DOWNLOAD", "TRANSCRIBE", "FILE"])
    for name in ("chip0", "chip1", "chip2"):
        assert len(window.findChildren(QLabel, name)) == 1, name


def test_post_route_chips_are_plain_text_chips_in_the_same_look(make, qtbot, box):
    window = make()
    box.set(Progress("details", 1000.0, None, route="post"))
    wait_for(qtbot, lambda: chip_names(window) == ["GET POST", "FILE"])
    for index in range(2):
        chip = label(window, f"chip{index}")
        assert chip.textFormat() == Qt.TextFormat.PlainText
        assert chip.property("role") == "chip" and chip.height() == 22
        assert chip.parent() is window.nowChips
    box.set(Progress("download", 1000.0, None))
    wait_for(qtbot, lambda: chip_names(window) == ["DOWNLOAD", "TRANSCRIBE", "FILE"])
    assert all(label(window, f"chip{i}").property("role") == "chip" for i in range(3))


# ---- Task 12: File it anyway, the notes deleted or changed by hand ---------------------------------------------------

DELETED_REPLY = "You deleted this on 3 Nov: How to tie a bowline knot (YouTube)."
HAND_NOTE = "youtube/2026-11-02-n8n-error-handling-abc123.md"
HAND_TITLE = "n8n error handling in 10 minutes"


def _hand(deleted=(), changed=(), added=(), renamed=()):
    """What the worker's scan hands over: ``deleted`` names (a bare name gets ``HAND_TITLE``), ``changed`` (edited) pairs,
    ``added`` pairs and ``renamed`` triples."""
    from transcript_shelf.commit import HandChanges

    return HandChanges(tuple(item if isinstance(item, tuple) else (item, HAND_TITLE) for item in deleted),
                       tuple(changed), tuple(added), tuple(renamed), None)


def deleted_reply(url="https://youtu.be/abc123", topic="n8n") -> Reply:
    return Reply("plain", DELETED_REPLY, again=(url, topic))


def test_a_deleted_refusal_shows_file_it_anyway_in_the_reply_rows_button(make, qtbot, box):
    window = make()
    box.reply(deleted_reply())
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    assert window.replyLine.text() == f"› {DELETED_REPLY}" and window.replyLine.property("kind") == "plain"
    assert window.replyButton.text() == "File it anyway"
    assert (window.replyButton.height(), window.replyButton.property("tone")) == (24, "accent")  # like Open note
    assert window.replyButton.objectName() == "replyButton"
    # one button on the line shows: Read (Task 24) is there for a reply with a note, and not for this one
    assert [b for b in window.replyRow.findChildren(QPushButton) if b.isVisibleTo(window)] == [window.replyButton]
    assert not window.readButton.isVisibleTo(window)


def test_pressing_file_it_anyway_adds_the_link_marked_again_and_says_where_it_stands(make, qtbot, box, line):
    window = make()
    box.reply(deleted_reply("https://youtu.be/abc123", "n8n"))
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Added as number 1. It comes off the deleted list once it is filed."
    (waiting,) = line.snapshot().waiting
    assert (waiting.url, waiting.topic, waiting.again) == ("https://youtu.be/abc123", "n8n", 1)
    assert not window.replyButton.isVisible()  # the reply moved on: no second press for the same refusal
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 1)  # and the board shows it at once


def test_pressing_file_it_anyway_for_a_dropped_file_adds_the_file_again(make, qtbot, box, line):
    from dataclasses import replace

    window = make()
    box.reply(replace(deleted_reply("https://youtu.be/abc123", "n8n"), again_file="C:/v/talk.mp4"))
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    (waiting,) = line.snapshot().waiting
    assert (waiting.url, waiting.file_path, waiting.source, waiting.again) == (
        "https://youtu.be/abc123", "C:/v/talk.mp4", "file", 1)


def test_file_it_anyway_pressed_for_a_link_already_in_the_line_uses_the_add_boxs_words(make, qtbot, box, line):
    window = make()
    line.add("https://youtu.be/abc123", "")
    box.reply(deleted_reply())
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Already waiting as number 1: https://youtu.be/abc123"
    assert len(line.snapshot().waiting) == 1 and line.snapshot().waiting[0].again == 1


def test_a_refusal_is_not_lost_to_plain_replies_that_arrive_in_the_same_poll(make, qtbot, box, line):
    window = make()
    window._timer.stop()  # both replies are there when the one poll looks
    box.reply(deleted_reply("https://youtu.be/abc123", "n8n"))
    box.say("commit: something was left out of the batch.")
    window._poll()
    assert window.replyLine.text() == f"› {DELETED_REPLY}" and window.replyButton.text() == "File it anyway"
    assert window.replyButton.isVisible()
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)  # and it still works
    assert line.snapshot().waiting[0].again == 1


def test_a_later_refusal_in_the_same_poll_wins_over_an_earlier_one_and_plain_replies_after_it(make, qtbot, box):
    window = make()
    window._timer.stop()
    box.reply(deleted_reply("https://youtu.be/first", ""))
    box.reply(deleted_reply("https://youtu.be/second", ""))
    box.say("Backup up to date.")
    window._poll()
    assert window._reply_again == ("https://youtu.be/second", "")


def test_plain_replies_in_one_poll_still_show_the_last(make, qtbot, box):
    window = make()
    window._timer.stop()
    box.say("one")
    box.say("two")
    window._poll()
    assert window.replyLine.text() == "› two"


def test_a_plain_reply_in_a_later_poll_replaces_the_refusal_as_before(make, qtbot, box):
    window = make()
    window._timer.stop()
    box.reply(deleted_reply())
    window._poll()
    box.say("Backup up to date.")
    window._poll()
    assert window.replyLine.text() == "› Backup up to date." and not window.replyButton.isVisible()


def test_a_later_reply_takes_the_button_away_and_open_note_comes_back_after_it(make, qtbot, box, opened, repo):
    window = make()
    box.reply(deleted_reply())
    wait_for(qtbot, lambda: window.replyButton.text() == "File it anyway")
    box.say("Added as number 3.")
    wait_for(qtbot, lambda: not window.replyButton.isVisible())
    note = repo / "tiktok" / "2026-11-19-a.md"
    box.reply(Reply("plain", "Already filed: A title (TikTok)", note))
    wait_for(qtbot, lambda: window.replyButton.isVisible() and window.replyButton.text() == "Open note")
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    assert opened == [note]  # Open note still opens the note, and File it anyway did nothing to the line


def test_the_buttons_label_and_the_refusal_are_plain_text(make, qtbot, box):
    window = make()
    box.reply(Reply("plain", f"You deleted this on 3 Nov: {HOSTILE} (YouTube).", again=("https://a", "")))
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    assert HOSTILE in window.replyLine.text() and window.replyLine.textFormat() == Qt.TextFormat.PlainText
    assert window.replyButton.text() == "File it anyway"


def test_a_note_deleted_by_hand_is_a_box_that_stays_until_the_scan_stops_finding_it(make, qtbot, box):
    window = make()
    box.set_hand_changes(_hand(deleted=[HAND_NOTE]))
    wait_for(qtbot, lambda: "hand_deleted" in window.notices.keys())
    frame = notice_frame(window, "hand_deleted")
    assert frame.objectName() == "notice" and frame.property("level") == "INFO"  # two buttons: a box of its own
    assert label(frame, "noticeTag").text() == "INFO" and label(frame, "noticeTitle").text() == "Deleted in your folder."
    assert label(frame, "noticeText").text() == (f"1 note was deleted outside the app: {HAND_TITLE}. It's still in the "
                                                 "library's history.")
    assert notice_button(window, "hand_deleted", "noticeOther").text() == "Bring it back"
    fix = notice_button(window, "hand_deleted", "noticeFix")
    assert fix.text() == "Finish deleting" and fix.property("tone") == "accent"  # the main action, second, in the accent
    assert len(frame.findChildren(QPushButton)) == 2  # nothing to dismiss
    box.set_hand_changes(_hand(deleted=[HAND_NOTE, "tiktok/2026-11-02-b-2.md"]))
    wait_for(qtbot, lambda: label(notice_frame(window, "hand_deleted"), "noticeText").text().startswith("2 notes were"))
    assert notice_button(window, "hand_deleted", "noticeOther").text() == "Bring them back"
    box.set_hand_changes(_hand())  # the deletion was finished
    wait_for(qtbot, lambda: "hand_deleted" not in window.notices.keys())
    assert not window.notices.isVisible()


def test_every_kind_of_hand_change_has_its_own_notice_in_the_designs_words(make, qtbot, box):
    window = make()
    box.set_hand_changes(_hand(changed=[(HAND_NOTE, HAND_TITLE)], added=[("youtube/my-own-notes.md", "my-own-notes.md")],
                               renamed=[("tiktok/2026-11-02-b-2.md", "tiktok/market-notes.md", "Market structure basics")]))
    wait_for(qtbot, lambda: len([k for k in window.notices.keys() if k.startswith("hand_")]) == 3)
    edited = notice_frame(window, "hand_edited")
    assert label(edited, "noticeTitle").text() == "Changed in your folder."
    assert label(edited, "noticeText").text() == f"You edited {HAND_TITLE}. Your edits aren't in the library's history yet."
    assert notice_button(window, "hand_edited", "noticeOther").text() == "Open note"
    assert notice_button(window, "hand_edited", "noticeFix").text() == "Save my edit"
    renamed = notice_frame(window, "hand_renamed")
    assert renamed.objectName() == "noticeRow" and label(renamed, "noticeTitle").text() == "Renamed in your folder."
    assert label(renamed, "noticeText").text() == "Market structure basics was renamed to market-notes.md. It's kept as it is."
    assert notice_button(window, "hand_renamed", "noticeFix").text() == "Save the new name"
    added = notice_frame(window, "hand_added")
    assert label(added, "noticeTitle").text() == "Added to your folder."
    assert label(added, "noticeText").text() == ("my-own-notes.md was added by hand. It's kept as it is, and isn't part of "
                                                 "the backup until you save it.")
    assert notice_button(window, "hand_added", "noticeFix").text() == "Save it"
    for key in ("hand_renamed", "hand_added"):  # a one-button row takes the level's colours...
        assert notice_button(window, key, "noticeFix").property("tone") != "accent"


def test_save_my_edits_for_several_notes_is_a_row_drawn_in_the_accent_colour(make, qtbot, box):
    window = make()
    box.set_hand_changes(_hand(changed=[(HAND_NOTE, HAND_TITLE), ("tiktok/2026-11-02-b-2.md", "Another")]))
    wait_for(qtbot, lambda: "hand_edited" in window.notices.keys())
    frame = notice_frame(window, "hand_edited")
    assert frame.objectName() == "noticeRow"
    assert label(frame, "noticeText").text() == (f"You edited 2 notes: {HAND_TITLE} · Another. Your edits aren't in the "
                                                 "library's history yet.")
    fix = notice_button(window, "hand_edited", "noticeFix")
    assert fix.text() == "Save my edits" and fix.property("tone") == "accent"  # ...except this one (drawing 9b)
    assert frame.findChild(QPushButton, "noticeOther") is None  # Open note only for one note


def test_open_note_on_the_edited_notice_opens_that_note(make, qtbot, box, opened, repo):
    window = make()
    box.set_hand_changes(_hand(changed=[(HAND_NOTE, HAND_TITLE)]))
    wait_for(qtbot, lambda: "hand_edited" in window.notices.keys())
    qtbot.mouseClick(notice_button(window, "hand_edited", "noticeOther"), Qt.MouseButton.LeftButton)
    assert opened == [repo / HAND_NOTE]


def test_a_hand_notice_goes_when_the_scan_no_longer_finds_it_and_the_others_stay(make, qtbot, box):
    window = make()
    box.set_hand_changes(_hand(deleted=[HAND_NOTE], changed=[(HAND_NOTE, HAND_TITLE), ("x/2026-11-02-c-3.md", "C")]))
    wait_for(qtbot, lambda: len([k for k in window.notices.keys() if k.startswith("hand_")]) == 2)
    box.set_hand_changes(_hand(deleted=[HAND_NOTE]))
    wait_for(qtbot, lambda: "hand_edited" not in window.notices.keys())
    assert sorted(window.notices.keys()) == ["hand_deleted"]
    box.set_hand_changes(_hand())
    wait_for(qtbot, lambda: window.notices.keys() == [])


def test_a_title_with_markup_in_a_hand_notice_is_shown_as_the_characters(make, qtbot, box):
    window = make()
    box.set_hand_changes(_hand(changed=[(HAND_NOTE, HOSTILE)], deleted=[("youtube/2026-11-02-b-2.md", HOSTILE)],
                               added=[("youtube/x.md", HOSTILE)]))
    wait_for(qtbot, lambda: len(window.notices.keys()) == 3)
    for key in ("hand_edited", "hand_deleted", "hand_added"):
        text = label(notice_frame(window, key), "noticeText")
        assert text.textFormat() == Qt.TextFormat.PlainText and HOSTILE in text.text()


def test_a_scan_that_failed_leaves_the_hand_notices_standing(make, qtbot, box):
    from transcript_shelf.commit import HandChanges

    window = make()
    box.set_hand_changes(_hand(deleted=[HAND_NOTE]))
    wait_for(qtbot, lambda: "hand_deleted" in window.notices.keys())
    box.set_hand_changes(HandChanges(problem="git status failed"))
    qtbot.wait(120)  # several polls
    assert "hand_deleted" in window.notices.keys()


def test_the_open_note_button_never_opens_a_path_outside_the_repo(make, qtbot, opened):
    from transcript_shelf import notices as notice_words

    window = make()
    for rel in ("../outside.md", "youtube/../../outside.md", "C:/Windows/x.md", "/x.md", "youtube\\..\\x.md", ""):
        window._notice_action(notice_words.hand_edited_notice(((rel, "x"),)), "open_hand_note")
    assert opened == []
    window._notice_action(notice_words.hand_edited_notice(((HAND_NOTE, "x"),)), "open_hand_note")
    assert opened == [window._repo / HAND_NOTE]


def test_an_unreadable_deleted_list_is_a_warning_box_that_clears_when_it_reads_again(make, qtbot, box, opened, repo):
    window = make()
    box.set_deleted_list_problem("not a list")
    wait_for(qtbot, lambda: "deleted_list" in window.notices.keys())
    frame = notice_frame(window, "deleted_list")
    assert frame.objectName() == "notice" and label(frame, "noticeTag").text() == "WARN"
    assert label(frame, "noticeTitle").text() == "Deleted list can't be read."
    assert label(frame, "noticeText").text() == ("deleted.json in your library can't be read, so deleted videos aren't "
                                                 "being refused. Fix or delete that file, or bring back its last saved copy.")
    assert notice_button(window, "deleted_list", "noticeOther").text() == "Show in folder"
    assert notice_button(window, "deleted_list", "noticeFix").text() == "Bring back the last saved copy"
    qtbot.mouseClick(notice_button(window, "deleted_list", "noticeOther"), Qt.MouseButton.LeftButton)
    assert opened == [repo]  # the library's folder
    box.set_deleted_list_problem(None)
    wait_for(qtbot, lambda: "deleted_list" not in window.notices.keys())


def test_hand_notices_do_not_count_as_needing_you_and_leave_other_notices_alone(make, qtbot, box, line):
    from transcript_shelf import notices as notice_words

    window = make()
    window.notices.set("stuck", notice_words.stuck_notice())
    box.set_hand_changes(_hand(deleted=[HAND_NOTE], changed=[(HAND_NOTE, HAND_TITLE)]))
    wait_for(qtbot, lambda: "hand_deleted" in window.notices.keys())
    assert window.notices.count("INFO") == 2 and window.notices.count("ERROR") == 1
    box.set_hand_changes(_hand())
    wait_for(qtbot, lambda: window.notices.keys() == ["stuck"])  # the stuck run's notice is not the scan's to clear


def test_hand_notices_stack_under_the_reply_line_and_never_move_the_add_box(make, qtbot, box):
    window = make()
    QApplication.processEvents()
    top = window.addBox.mapTo(window, QPoint(0, 0)).y()
    box.set_hand_changes(_hand(deleted=[HAND_NOTE], changed=[(HAND_NOTE, HAND_TITLE)]))
    box.set_deleted_list_problem("not a list")
    wait_for(qtbot, lambda: len(window.notices.keys()) == 3)
    assert window.addBox.mapTo(window, QPoint(0, 0)).y() == top
    assert shown_keys(window) == ["hand_deleted", "hand_edited", "deleted_list"]  # (all boxes now; rows come after boxes)


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_task12_screenshots_in_both_themes(qtbot, qapp, tmp_path, box, clock, wall, mode):
    """Grab the window's own widget (``QWidget.grab``) in each new state; into ``T12_SHOTS`` when that names a folder,
    else into the test's own folder. Each picture must show the window: not blank, and the notice must be drawn."""
    folder = Path(os.environ["T12_SHOTS"]) if os.environ.get("T12_SHOTS") else tmp_path
    folder.mkdir(parents=True, exist_ok=True)
    theme.apply(qapp, mode)
    states = {
        "refusal": lambda w, b: b.reply(deleted_reply()),
        "deleted-by-hand": lambda w, b: b.set_hand_changes(_hand(deleted=[HAND_NOTE])),
        "left-for-you": lambda w, b: b.set_hand_changes(_hand(changed=[(HAND_NOTE, HAND_TITLE)])),
        "list-unreadable": lambda w, b: b.set_deleted_list_problem("not a list"),
        "all-three": lambda w, b: (b.set_hand_changes(_hand(deleted=[HAND_NOTE], changed=[(HAND_NOTE, HAND_TITLE)])),
                                   b.set_deleted_list_problem("not a list")),
    }
    plain = None
    for name, arrange in states.items():
        fake = FakeLine()
        _fill_board(fake)
        shot_box = ProgressBox()
        window = MainWindow(fake, shot_box, [], False, lambda target: None, tmp_path / "home", tmp_path / "transcripts",
                            lambda: ["python"], clock=clock, wall=wall, poll_ms=3_600_000)
        qtbot.addWidget(window)
        window.show()
        window.resize(1040, 760)
        arrange(window, shot_box)
        window._poll()
        QApplication.processEvents()
        image = window.grab().toImage()
        path = folder / f"task12-{mode}-{name}.png"
        assert image.save(str(path)), path
        assert path.stat().st_size > 5000 and (image.width(), image.height()) == (1040, 760)
        if name != "refusal":
            assert window.notices.isVisible() and window.notices.keys()
        if name == "refusal":
            assert window.replyButton.isVisible()
            plain = image
        window.close()
    assert plain is not None


NARROW_WIDTH = 440


def _inside_the_window(window, widget) -> bool:
    top_left = widget.mapTo(window, QPoint(0, 0))
    return (widget.isVisible() and top_left.x() >= 0 and top_left.y() >= 0
            and top_left.x() + widget.width() <= window.width() and top_left.y() + widget.height() <= window.height())


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_task12_screenshots_at_the_narrow_width_with_every_button_inside_the_window(qtbot, qapp, tmp_path, clock, wall,
                                                                                    mode):
    """The same states as the wide pictures at about 440 px (the narrow layout): grabbed from the widget, the reply
    line's button and every notice's button visible and wholly inside the window, and each notice and its words too
    (no clipped notice)."""
    folder = Path(os.environ["T12_SHOTS"]) if os.environ.get("T12_SHOTS") else tmp_path
    folder.mkdir(parents=True, exist_ok=True)
    theme.apply(qapp, mode)
    states = {
        "refusal": lambda b: b.reply(deleted_reply()),
        "deleted-by-hand": lambda b: b.set_hand_changes(_hand(deleted=[HAND_NOTE])),
        "left-for-you": lambda b: b.set_hand_changes(_hand(changed=[(HAND_NOTE, HAND_TITLE)])),
        "list-unreadable": lambda b: b.set_deleted_list_problem("not a list"),
        "all-three": lambda b: (b.set_hand_changes(_hand(deleted=[HAND_NOTE], changed=[(HAND_NOTE, HAND_TITLE)])),
                                b.set_deleted_list_problem("not a list")),
    }
    buttons_checked = 0
    for name, arrange in states.items():
        fake = FakeLine()
        _fill_board(fake)
        shot_box = ProgressBox()
        window = MainWindow(fake, shot_box, [], False, lambda target: None, tmp_path / "home", tmp_path / "transcripts",
                            lambda: ["python"], clock=clock, wall=wall, poll_ms=3_600_000)
        qtbot.addWidget(window)
        window.show()
        window.resize(NARROW_WIDTH, 760)
        arrange(shot_box)
        window._poll()
        QApplication.processEvents()
        image = window.grab().toImage()
        path = folder / f"task12-narrow-{mode}-{name}.png"
        assert image.save(str(path)), path
        assert (image.width(), image.height()) == (NARROW_WIDTH, 760) and path.stat().st_size > 5000
        if name == "refusal":
            buttons = [window.replyButton]
        else:
            assert window.notices.isVisible() and window.notices.keys()
            buttons = [b for b in window.notices.findChildren(QPushButton) if b.isVisible()]
            assert buttons  # every one of these notices has buttons now
        for button in buttons:
            assert _inside_the_window(window, button), (name, button.text())
            buttons_checked += 1
        for frame in (f for f in window.notices.findChildren(QFrame) if f.property("noticeKey")):
            assert _inside_the_window(window, frame), (name, frame.property("noticeKey"))
            for words in frame.findChildren(QLabel):
                assert _inside_the_window(window, words), (name, words.text())
        window.close()
    # the refusal's one, then two each for Deleted in your folder, Changed in your folder and the unreadable list, then all six
    assert buttons_checked == 1 + 2 + 2 + 2 + 6

# ---- Task 10: a video file in place of a link ------------------------------------------------------------------------

import transcript_shelf.window as window_module  # noqa: E402
from PySide6.QtCore import QMimeData, QPointF, QUrl  # noqa: E402
from PySide6.QtGui import QDragEnterEvent, QDropEvent  # noqa: E402
from PySide6.QtWidgets import QFileDialog  # noqa: E402

DROPPED = "A file was dropped on the window. Press Add, or type tags after it."
FOLDER_REFUSED = "Drop one video or audio file, not a folder."
COPY_WORDS = "The file is copied when its turn comes; yours is never moved."
FILE_NOTE_WORDS = "Your file is in the line as number {n}; this leaves once it is filed."


@pytest.fixture
def video(tmp_path):
    folder = tmp_path / "Videos"
    folder.mkdir()
    path = folder / "Course week 3.mp4"
    path.write_bytes(b"x")
    return path


def native(path) -> str:
    return str(path).replace("/", "\\")


COPY = Qt.DropAction.CopyAction
MOVE = Qt.DropAction.MoveAction


def _drag(event_type, urls, actions=COPY):
    mime = QMimeData()
    mime.setUrls(urls)
    if event_type is QDragEnterEvent:
        event = QDragEnterEvent(QPoint(5, 5), actions, mime, Qt.MouseButton.LeftButton,
                                Qt.KeyboardModifier.NoModifier)
    else:
        event = QDropEvent(QPointF(5, 5), actions, mime, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier)
    event.ignore()  # so that "accepted" afterwards is the window's own answer
    return event, mime


def drag_over(window, *urls, actions=COPY) -> bool:
    event, _mime = _drag(QDragEnterEvent, list(urls), actions)
    window.dragEnterEvent(event)
    return event.isAccepted()


def drop_on(window, *urls, actions=COPY) -> bool:
    event, _mime = _drag(QDropEvent, list(urls), actions)
    window.dropEvent(event)
    return event.isAccepted()


def file_url(path) -> QUrl:
    return QUrl.fromLocalFile(str(path))


def border_colour(window) -> str:
    """The colour of the add box's left border as drawn (a pixel of the grabbed window)."""
    QApplication.processEvents()
    image = window.grab().toImage()
    point = window.addBox.mapTo(window, QPoint(0, window.addBox.height() // 2))
    return image.pixelColor(point.x(), point.y()).name()


def test_the_window_takes_drops_and_the_add_box_does_not(make):
    window = make()
    assert window.acceptDrops() is True
    assert window.addBox.acceptDrops() is False  # so a dropped file reaches the window, never typed in as a URL


def test_a_drag_is_taken_for_local_files_and_for_nothing_else(make, tmp_path, video):
    window = make()
    folder = tmp_path / "Videos"
    assert drag_over(window, file_url(video))
    assert drag_over(window, file_url(folder))  # taken so that the drop can say why it is refused
    assert drag_over(window, file_url(video), file_url(video))
    assert not drag_over(window, QUrl("https://example.com/v.mp4"))
    assert not drag_over(window)  # no addresses at all (a dragged piece of text)


def test_drop_types_quoted_path(make, qtbot, video):
    window = make()
    assert drop_on(window, file_url(video))
    assert window.addBox.text() == f'"{native(video)}"'  # the path, always in quotes
    assert window.replyLine.text() == f"› {DROPPED}" and window.replyLine.property("kind") == "plain"
    assert window.focusWidget() is window.addBox  # ready for tags, and for Enter
    assert window.addBox.property("dropping") is True
    assert window._line.snapshot().waiting == []  # typed, not added: the person presses Add


def test_a_path_without_spaces_is_quoted_too(make, tmp_path):
    window = make()
    plain = tmp_path / "talk.mp4"
    plain.write_bytes(b"x")
    drop_on(window, file_url(plain))
    assert window.addBox.text() == f'"{native(plain)}"'


def test_a_dropped_file_then_add_puts_the_file_in_the_line(make, qtbot, line, video):
    window = make()
    drop_on(window, file_url(video))
    qtbot.mouseClick(window.addButton, Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == (
        f"› Added as number 1: Course week 3.mp4. No link, so it is filed under other. {COPY_WORDS}")
    [item] = line.snapshot().waiting
    assert (item.url, item.source, item.file_path) == ("", "file", native(video)) and item.file_id.startswith("file-")
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 1)
    assert waiting_texts(waiting_rows(window)[0]) == ["1", "Course week 3.mp4", "no link, filed under other · your file"]
    assert window.addBox.text() == ""


def test_tags_typed_after_the_dropped_path_go_with_it(make, qtbot, line, video):
    window = make()
    drop_on(window, file_url(video))
    window.addBox.setText(window.addBox.text() + " Python, n8n")
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)
    [item] = line.snapshot().waiting
    assert item.topic == "python, n8n"


def test_a_dropped_folder_is_refused_and_the_box_is_left_alone(make, video):
    window = make()
    window.addBox.setText("keep this")
    assert not drop_on(window, file_url(video.parent))
    assert window.replyLine.text() == f"› {FOLDER_REFUSED}" and window.replyLine.property("kind") == "bad"
    assert window.addBox.text() == "keep this" and window.addBox.property("dropping") is False


def test_several_dropped_files_are_refused_with_the_same_words(make, video, tmp_path):
    window = make()
    other = tmp_path / "two.mp4"
    other.write_bytes(b"y")
    assert not drop_on(window, file_url(video), file_url(other))
    assert window.replyLine.text() == f"› {FOLDER_REFUSED}" and window.addBox.text() == ""


def test_a_dropped_web_address_does_nothing(make):
    window = make()
    assert not drop_on(window, QUrl("https://example.com/v.mp4"))
    assert window.addBox.text() == "" and not window.replyRow.isVisible()


def test_a_missing_dropped_file_is_refused_when_it_is_added_not_when_it_is_dropped(make, qtbot, tmp_path):
    window = make()
    drop_on(window, file_url(tmp_path / "gone.mp4"))
    assert window.addBox.text() == f'"{native(tmp_path / "gone.mp4")}"'  # not a folder: typed, whatever is there later
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)
    assert window.replyLine.text() == "› File not found: check the location and try again."
    assert window.replyLine.property("kind") == "bad"


def test_a_drop_works_while_a_problem_blocks_adding(make, qtbot, line, video):
    window = make(blocked=True)
    drop_on(window, file_url(video))
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)
    assert window.replyLine.text() == "› Added as number 1: Course week 3.mp4. It starts once the problem is fixed."
    assert len(line.snapshot().waiting) == 1


def test_the_accent_border_stays_from_the_drop_until_it_is_submitted_or_emptied(make, qtbot, video):
    window = make()
    accent = theme.TOKENS["dark"]["accent"]
    assert window.addBox.property("dropping") is False and window.addBox.styleSheet() == ""
    drop_on(window, file_url(video))
    assert window.addBox.property("dropping") is True and accent in window.addBox.styleSheet()
    window.addBox.setText(window.addBox.text() + " tag")  # typing after it keeps the border
    assert window.addBox.property("dropping") is True
    window.addBox.clear()  # emptied: back to the line colour
    assert window.addBox.property("dropping") is False and window.addBox.styleSheet() == ""
    drop_on(window, file_url(video))
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)  # submitted
    assert window.addBox.property("dropping") is False and window.addBox.styleSheet() == ""


def test_submitting_text_that_stays_in_the_box_still_clears_the_border(make, qtbot, video):
    window = make()
    drop_on(window, file_url(video))
    window.addBox.setText("   ")  # the path was replaced by spaces: not empty, so the border is still amber
    assert window.addBox.property("dropping") is True
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)  # the empty reply leaves the text in the box
    assert window.addBox.text() == "   " and window.addBox.property("dropping") is False
    assert window.addBox.styleSheet() == ""


def colour_name(hex_text: str) -> str:
    from PySide6.QtGui import QColor

    return QColor(hex_text).name()


def test_the_drop_border_is_really_drawn_in_the_accent_colour(make, video):
    window = make()
    tokens = theme.TOKENS["dark"]
    window.addButton.setFocus()  # the box's own focus border (a lighter amber) is not what is looked at first
    assert border_colour(window) == colour_name(tokens["line"])  # the pixel really is the border, not the fill
    drop_on(window, file_url(video))
    assert window.focusWidget() is window.addBox
    assert border_colour(window) == colour_name(tokens["accent"])  # even with the focus in the box
    window.addBox.clear()
    window.addButton.setFocus()
    assert border_colour(window) == colour_name(tokens["line"])


def test_a_drag_that_offers_only_move_is_refused_so_the_original_cannot_be_moved(make, video):
    window = make()
    window.addBox.setText("keep")
    assert not drag_over(window, file_url(video), actions=MOVE)
    assert not drop_on(window, file_url(video), actions=MOVE)
    assert window.addBox.text() == "keep" and window.addBox.property("dropping") is False
    assert video.exists()


def test_a_drag_that_offers_copy_and_move_is_taken_as_a_copy_only(make, video):
    window = make()
    enter, _mime = _drag(QDragEnterEvent, [file_url(video)], COPY | MOVE)
    window.dragEnterEvent(enter)
    assert enter.isAccepted() and enter.dropAction() == COPY
    drop, _mime3 =_drag(QDropEvent, [file_url(video)], COPY | MOVE)
    window.dropEvent(drop)
    assert drop.isAccepted() and drop.dropAction() == COPY  # whatever the source proposed, the answer is Copy
    assert window.addBox.text() == f'"{native(video)}"'


NETWORK_WORDS = "That file is on a network drive. Copy it to this laptop first, then drop it."


@pytest.mark.parametrize("address", ["file://server/share/a.mp4", "file://localhost/C:/Videos/a.mp4",
                                     "file:////server/share/a.mp4"])
def test_a_dropped_network_path_is_refused_as_text_without_touching_the_disk(make, monkeypatch, address):
    window = make()
    window.addBox.setText("keep")
    touched = []
    for name in ("is_dir", "is_file", "exists"):
        monkeypatch.setattr(Path, name, lambda self, *a, **k: touched.append(self) or False)
    assert not drop_on(window, QUrl(address))
    assert window.replyLine.text() == f"› {NETWORK_WORDS}" and window.replyLine.property("kind") == "bad"
    assert window.addBox.text() == "keep" and window.addBox.property("dropping") is False
    assert touched == []


def test_a_network_path_among_several_dropped_files_gets_the_network_words(make, video, monkeypatch):
    window = make()
    assert not drop_on(window, file_url(video), QUrl("file://server/share/b.mp4"))
    assert window.replyLine.text() == f"› {NETWORK_WORDS}" and window.addBox.text() == ""


@pytest.mark.parametrize("chosen", ["\\\\server\\share\\a.mp4", "//server/share/a.mp4"])
def test_drop_file_refuses_a_network_path_from_the_picker(make_fake, qtbot, fake, monkeypatch, chosen):
    fake.seed_failed("https://a.example/1", "download", "Gone.", title="One")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    window.addBox.setText("keep")
    picks(monkeypatch, chosen)
    qtbot.mouseClick(button(needs_rows(window)[0], "dropFileButton"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == f"› {NETWORK_WORDS}" and window.replyLine.property("kind") == "bad"
    assert window.addBox.text() == "keep" and window.addBox.property("dropping") is False


def test_the_placeholder_is_short_on_a_narrow_window(make, qtbot):
    window = make()
    window.resize(480, 720)
    wait_for(qtbot, lambda: window.addBox.placeholderText() == "Paste a link or drop a file")
    window.resize(1040, 760)
    wait_for(qtbot, lambda: window.addBox.placeholderText() == "Paste a link, then tags · or drop a video file")
    assert window.addBox.accessibleName() == "Link or video file"


def test_a_folder_typed_in_the_add_box_is_refused_and_the_box_is_cleared(make, qtbot, tmp_path):
    window = make()
    window.addBox.setText(f'"{native(tmp_path)}"')
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)
    assert window.replyLine.text() == f"› {FOLDER_REFUSED}" and window.replyLine.property("kind") == "bad"
    assert window.addBox.text() == ""


# -- the Drop file… button -----------------------------------------------------------------------------------------


def test_the_file_picker_is_titled_and_filtered_as_the_design_says(monkeypatch, qtbot):
    asked = []

    def fake_dialog(parent, title, start, filters):
        asked.append((parent, title, start, filters))
        return "C:/Users/you/Videos/talk.mp4", filters

    monkeypatch.setattr(QFileDialog, "getOpenFileName", fake_dialog)
    parent = QWidget()
    qtbot.addWidget(parent)
    assert window_module._ask_for_file(parent) == "C:/Users/you/Videos/talk.mp4"
    assert asked == [(parent, "Choose the video or audio file", "",
                      "Video and audio files (*.mp4 *.mkv *.webm *.mov *.avi *.m4v *.mp3 *.m4a *.wav *.aac *.ogg "
                      "*.opus *.flac);;All files (*)")]
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: ("", ""))  # Cancel
    assert window_module._ask_for_file(parent) == ""


def picks(monkeypatch, path):
    monkeypatch.setattr(window_module, "_ask_for_file", lambda parent: path)


def test_drop_file_types_the_path_the_link_and_the_tags(make_fake, qtbot, fake, monkeypatch):
    fake.seed_failed("https://a.example/1", "download", "Gone.", topic="python, ai", title="One")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    picks(monkeypatch, "C:/Users/you/Videos/Course week 3.mp4")  # the dialog answers with slashes
    qtbot.mouseClick(button(needs_rows(window)[0], "dropFileButton"), Qt.MouseButton.LeftButton)
    assert window.addBox.text() == '"C:\\Users\\you\\Videos\\Course week 3.mp4" https://a.example/1 python, ai'
    assert window.addBox.property("dropping") is True
    assert window.focusWidget() is window.addBox
    assert fake.calls == []  # typed only: nothing is added until Add


def test_drop_file_without_tags_leaves_no_trailing_space(make_fake, qtbot, fake, monkeypatch):
    fake.seed_failed("https://a.example/1", "download", "Gone.", title="One")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    picks(monkeypatch, "C:\\Videos\\a.mp4")
    qtbot.mouseClick(button(needs_rows(window)[0], "dropFileButton"), Qt.MouseButton.LeftButton)
    assert window.addBox.text() == '"C:\\Videos\\a.mp4" https://a.example/1'


def test_drop_file_cancel_changes_nothing(make_fake, qtbot, fake, monkeypatch):
    fake.seed_failed("https://a.example/1", "download", "Gone.", title="One")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    window.addBox.setText("keep")
    window.show_reply(Reply("plain", "before"))
    picks(monkeypatch, "")
    qtbot.mouseClick(button(needs_rows(window)[0], "dropFileButton"), Qt.MouseButton.LeftButton)
    assert window.addBox.text() == "keep" and window.addBox.property("dropping") is False
    assert window.replyLine.text() == "› before"


def test_drop_file_acts_on_its_own_row_by_id(make_fake, qtbot, fake, monkeypatch):
    fake.seed_failed("https://a.example/1", "download", "Gone.", title="One")
    two = fake.seed_failed("https://a.example/2", "download", "Gone.", topic="ai", title="Two")
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 2)
    picks(monkeypatch, "C:\\a.mp4")
    row_two = next(r for r in needs_rows(window) if needs_texts(r)[1] == "Two")
    fake.seed_failed("https://a.example/0", "download", "Gone.", title="Zero")  # a row appears before it is pressed
    qtbot.mouseClick(button(row_two, "dropFileButton"), Qt.MouseButton.LeftButton)
    assert window.addBox.text() == f'"C:\\a.mp4" {two.url} ai'


def test_drop_file_then_add_puts_the_file_in_the_line_and_the_failed_row_says_so(make, qtbot, line, video, monkeypatch):
    line.add(LINK, "python")
    failed = line.next()
    line.fail(failed.id, "download", "Could not download that video: it was removed or is private.")
    window = make()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    assert window.findChild(QLabel, "rowFileNote") is None  # nothing to say yet
    picks(monkeypatch, str(video))
    qtbot.mouseClick(button(needs_rows(window)[0], "dropFileButton"), Qt.MouseButton.LeftButton)
    qtbot.mouseClick(window.addButton, Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == (
        f"› Added as number 1: Course week 3.mp4, with its TikTok link. {COPY_WORDS}")
    [file_item] = line.snapshot().waiting
    assert (file_item.url, file_item.topic, file_item.file_path) == (LINK, "python", native(video))
    wait_for(qtbot, lambda: window.findChild(QLabel, "rowFileNote") is not None)
    note = label(window, "rowFileNote")
    assert note.text() == FILE_NOTE_WORDS.format(n=1)  # the file's own number in Waiting
    assert note.textFormat() == Qt.TextFormat.PlainText
    line.next()  # the file starts
    wait_for(qtbot, lambda: label(window, "rowFileNote").text() ==
             "Your file is running now; this leaves once it is filed.")
    line.fail(file_item.id, "transcribe", "x")  # the file failed: the link's row has nothing to say about it
    wait_for(qtbot, lambda: len(needs_rows(window)) == 2)
    assert [r for r in needs_rows(window) if r.findChild(QLabel, "rowFileNote") is not None] == []


def test_the_file_note_is_absent_without_a_file_for_that_link(make_fake, qtbot, fake):
    fake.seed_failed("https://a.example/1", "download", "Gone.", title="One")
    fake.seed("https://a.example/1", title="the link again")  # a link row, not a file
    fake.seed("https://a.example/9", file_path="C:\\a.mp4", source="file")  # another link's file
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    assert needs_rows(window)[0].findChild(QLabel, "rowFileNote") is None


def test_waiting_rows_for_files_and_marked_again_links(make_fake, qtbot, fake):
    fake.seed("", file_path="C:\\Users\\you\\Videos\\Course week 3.mp4", source="file")
    fake.seed("https://www.facebook.com/watch/?v=1", "ai, n8n", file_path="D:\\Clips\\a b.mkv", source="file")
    fake.seed("https://www.youtube.com/watch?v=abc", "motion", title="A talk", platform="youtube", again=1)
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 3)
    assert [waiting_texts(r) for r in waiting_rows(window)] == [
        ["1", "Course week 3.mp4", "no link, filed under other · your file"],
        ["2", "a b.mkv", "Facebook link · your file · ai, n8n"],
        ["3", "A talk", "YouTube · filed again on purpose · motion"],
    ]


def test_a_failed_file_row_shows_its_name_its_step_and_no_drop_button(make_fake, qtbot, fake):
    fake.seed_failed("", "transcribe", "That file can't be read as video or audio.", file_path="C:\\Videos\\clip.mp4",
                     source="file")
    fake.seed_failed("", "download", "x", file_path="C:\\Videos\\odd.mp4", source="file")  # never made, but safe
    window = make_fake()
    wait_for(qtbot, lambda: len(needs_rows(window)) == 2)
    first, second = needs_rows(window)
    assert needs_texts(first)[1:] == ["clip.mp4", "Other site", "TRANSCRIBE", "That file can't be read as video or audio."]
    assert button(first, "dropFileButton").isHidden() and button(second, "dropFileButton").isHidden()


def test_remove_on_a_waiting_file_says_what_was_removed(make_fake, qtbot, fake):
    fake.seed("", file_path="C:\\Users\\you\\Videos\\Course week 3.mp4", source="file")
    window = make_fake()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 1)
    qtbot.mouseClick(button(waiting_rows(window)[0], "removeButton"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Removed: Course week 3.mp4. Drop it again to put it back."


def test_now_on_the_file_route_shows_transcribe_and_file(make, qtbot, box, clock):
    window = make()
    box.set(Progress("transcribe", 1000.0, None, route="file"))
    box.set_info("Course week 3", "other")
    clock.now = 1003.0
    wait_for(qtbot, lambda: window.nowElapsed.text() == "transcribe · 0:03")
    assert chip_names(window) == ["TRANSCRIBE", "FILE"]
    assert [label(window, f"chip{i}").property("state") for i in range(2)] == ["active", "waiting"]
    assert window.nowDetail.text() == "getting ready" and window.nowTitle.text() == "Course week 3"
    box.set(Progress("details", 1000.0, None, route="file"))
    wait_for(qtbot, lambda: window.nowDetail.text() == "looking up the link's details")
    assert label(window, "chip0").property("state") == "active"
    box.set(Progress("write", 1005.0, 84, route="file"))
    clock.now = 1006.0
    wait_for(qtbot, lambda: window.nowElapsed.text() == "file · 0:01")
    assert [label(window, f"chip{i}").property("state") for i in range(2)] == ["done", "active"]


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_file_screenshots_in_both_themes(qtbot, qapp, tmp_path, box, clock, wall, mode, video):
    """Grab the window's own widget in each new state of this task. Into ``T10_SHOTS`` when that names a folder, else
    into the test's own folder."""
    folder = Path(os.environ["T10_SHOTS"]) if os.environ.get("T10_SHOTS") else tmp_path
    folder.mkdir(parents=True, exist_ok=True)
    theme.apply(qapp, mode)
    tokens = theme.TOKENS[mode]

    def build(fake, the_box=None):
        window = MainWindow(fake, the_box or ProgressBox(), [], False, lambda target: None, tmp_path / "home",
                            tmp_path / "transcripts", lambda: ["python"], clock=clock, wall=wall, poll_ms=3_600_000)
        qtbot.addWidget(window)
        window.show()
        window.resize(1040, 760)
        QApplication.processEvents()
        return window

    def save(window, name):
        QApplication.processEvents()
        image = window.grab().toImage()
        path = folder / f"file-{mode}-{name}.png"
        assert image.save(str(path)), path
        assert path.stat().st_size > 5000 and (image.width(), image.height()) == (1040, 760)
        colours = {image.pixelColor(x, y).name() for x in range(0, 1040, 13) for y in range(0, 760, 13)}
        assert len(colours) >= 6, (mode, name)
        return image

    def accent_at_border(window, image):
        point = window.addBox.mapTo(window, QPoint(0, window.addBox.height() // 2))
        return image.pixelColor(point.x(), point.y()).name()

    fake = FakeLine()
    dropped = build(fake)
    drop_on(dropped, file_url(video))
    dropped.addBox.clearFocus()
    image = save(dropped, "dropped")
    assert accent_at_border(dropped, image) == colour_name(tokens["accent"])  # the border really is accent

    fake = FakeLine()
    fake.seed("", file_path="C:\\Users\\you\\Videos\\Course week 3.mp4", source="file")
    fake.seed("https://www.facebook.com/watch/?v=1", "ai, n8n", file_path="D:\\Clips\\Lecture 4.mkv", source="file")
    fake.seed("https://www.youtube.com/watch?v=abc", "motion", title="How I automate onboarding", platform="youtube",
              again=1)
    waiting = build(fake)
    waiting.show_reply(Reply("plain", "Added as number 2: Lecture 4.mkv, with its Facebook link. " + COPY_WORDS))
    save(waiting, "waiting")

    fake = FakeLine()
    fake.seed_failed("https://www.facebook.com/watch/?v=2", "download",
                     "Could not download that video: it was removed or is private.", title="Removed video")
    fake.seed_failed("", "transcribe", "That file can't be read as video or audio.",
                     file_path="C:\\Users\\you\\Videos\\notes.txt", source="file")
    fake.seed_failed("", "transcribe", "File not found: it was moved or deleted after it was added.",
                     file_path="C:\\Users\\you\\Videos\\gone.mp4", source="file")
    fake.seed("https://www.facebook.com/watch/?v=2", file_path="C:\\Users\\you\\Videos\\Removed video.mp4", source="file")
    needs = build(fake)
    save(needs, "needs-you")

    the_box = ProgressBox()
    the_box.set(Progress("transcribe", 1000.0, 600, None, 250.0, 600.0, route="file"))
    the_box.set_info("Course week 3", "other")
    running = build(FakeLine(), the_box)
    running.show_reply(Reply("plain", "Filed: Course week 3 (Other site)"))
    save(running, "now")


# ---- Task 22, half 1: folder mode hides the backup; a row from another folder; every note path through note_path -----

def drive(window, box, qtbot, polls=3):
    """Let the window read what the worker left in the box, a few times."""
    for _ in range(polls):
        window._poll()
        qtbot.wait(5)


def test_folder_mode_backup_controls_hidden(make_fake, qtbot, box, repo):
    from transcript_shelf.commit import HandChanges

    def say_everything_about_the_backup():
        box.set_backup(BackupState("pending", notes=3))
        box.set_hand_changes(HandChanges(deleted=(("youtube/a.md", "A"),), edited=(("tiktok/b.md", "B"),)))

    library = make_fake()  # the same words in a library: the chip, the notice and the hand notices are all shown
    say_everything_about_the_backup()
    wait_for(qtbot, lambda: "backup" in shown_keys(library))
    assert library.findChild(QFrame, "sinceBackup").isVisibleTo(library)
    assert any(key.startswith("hand") for key in shown_keys(library))
    library._timer.stop()

    window = make_fake(keep_as="folder")
    drive(window, box, qtbot)
    assert not [key for key in shown_keys(window) if key == "backup" or key.startswith("hand")]
    assert not window.findChild(QFrame, "sinceBackup").isVisibleTo(window)
    assert window.sinceBackupText.text() == "" and not window.sinceBackupText.isVisibleTo(window)
    window._backup_now()  # a press that cannot come from a button still does nothing
    window._notice_action(Notice("WARN", "backup", "x", "Try now", "backup_now"), "backup_now")
    assert box.take_backup_request() is False
    assert window.replyRow.isHidden()  # no "Trying the backup now."


def test_a_recheck_that_finds_the_mode_changed_shows_or_hides_the_backup(make_fake, qtbot, box, repo):
    window = make_fake(recheck=lambda: Recheck([], False, repo, keep_as="folder"))
    box.set_backup(BackupState("after_line"))
    wait_for(qtbot, lambda: window.findChild(QFrame, "sinceBackup").isVisibleTo(window))
    window._check_again()
    drive(window, box, qtbot)
    assert not window.findChild(QFrame, "sinceBackup").isVisibleTo(window)


def test_a_row_filed_in_another_folder_cannot_be_opened(make_fake, qtbot, fake, opened, repo):
    from transcript_shelf.line import folder_key

    fake.filed_rows += [filed("Here", rel="youtube/a.md", folder=folder_key(repo), at=NOON),
                        filed("There", rel="youtube/b.md", folder=folder_key(repo.parent / "Old"), at=NOON - 1),
                        filed("Legacy", rel="youtube/c.md", folder=None, at=NOON - 2)]
    window = make_fake()
    wait_for(qtbot, lambda: len(rows(window)) == 3)
    by_name = {b.accessibleName(): b for b in window.filedList.findChildren(QPushButton, "openNoteButton")}
    there = by_name["Open note: There"]
    assert not there.isEnabled() and there.toolTip() == "Filed in another transcripts folder"
    for name in ("Open note: Here", "Open note: Legacy"):  # this folder's own, and a row from before folders were recorded
        assert by_name[name].isEnabled() and by_name[name].toolTip() == ""
    qtbot.mouseClick(there, Qt.MouseButton.LeftButton)
    window._open_filed_note("youtube/b.md", folder_key(repo.parent / "Old"))  # and not through any other way in
    assert opened == []
    qtbot.mouseClick(by_name["Open note: Here"], Qt.MouseButton.LeftButton)
    assert opened == [repo / "youtube" / "a.md"]


def test_a_row_stays_disabled_until_the_folder_it_was_filed_in_is_the_current_one_again(make_fake, qtbot, fake, repo):
    from transcript_shelf.line import folder_key

    other = repo.parent / "Other"
    fake.filed_rows.append(filed("Moved", rel="youtube/a.md", folder=folder_key(other)))
    window = make_fake(repo=repo)
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    assert not button(rows(window)[0], "openNoteButton").isEnabled()
    window._recheck = lambda: Recheck([], False, other)  # Check again finds the settings point at the other folder now
    window._check_again()
    wait_for(qtbot, lambda: button(rows(window)[0], "openNoteButton").isEnabled())


@pytest.mark.parametrize("rel", ["../outside.md", "youtube/../../outside.md", "youtube\\x.md", "unknown/x.md", "x.md",
                                 "youtube/a:b.md", "/youtube/x.md"])
def test_open_note_refuses_a_stored_path_that_is_not_a_note_path_in_plain_words(make_fake, qtbot, fake, opened, rel):
    fake.filed_rows.append(filed("Odd", rel=rel))
    window = make_fake()
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    qtbot.mouseClick(button(rows(window)[0], "openNoteButton"), Qt.MouseButton.LeftButton)
    assert opened == []
    assert window.replyLine.text() == "› That note is not inside the transcripts folder, so it was not opened."
    assert window.replyLine.property("kind") == "bad"


def test_open_note_refuses_a_note_behind_a_link_and_one_that_resolves_outside(make_fake, qtbot, fake, opened, tmp_path):
    from test_repo import make_dir_link

    folder = tmp_path / "Notes"
    inner = folder / "kept"
    inner.mkdir(parents=True)
    (inner / "a.md").write_text("x", encoding="utf-8")
    make_dir_link(folder / "youtube", inner)  # a link to a folder inside the folder is still a link
    fake.filed_rows.append(filed("Behind a link", rel="youtube/a.md"))
    window = make_fake(repo=folder)
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    qtbot.mouseClick(button(rows(window)[0], "openNoteButton"), Qt.MouseButton.LeftButton)
    assert opened == []
    assert window.replyLine.text() == "› That note is not inside the transcripts folder, so it was not opened."
    window._open_hand_note("youtube/a.md")  # a "Left for you" notice goes the same way
    assert opened == []


# ---- Task 22, half 2: Use the processor instead -----------------------------------------------------------------------------

ENGINE_WORDS = "The speech engine could not be used on the graphics card. The audio is kept at: C:/runs/2/a.mp3"


class Devices:
    """The device the window is told the worker uses now, and the switcher it starts a switch on: a switch that is begun
    is a ``SwitchRun`` the test drives (``report``, ``finish``), as the real thread would."""

    def __init__(self):
        from transcript_shelf.engine_setup import SetupResult

        self.device = "gpu"
        self.started: list[str] = []
        self.run = None
        self.refuse: str | None = None
        self.busy = False
        self._result = SetupResult

    def start(self, device):
        from transcript_shelf.switcher import SwitchRun

        self.started.append(device)
        self.run = SwitchRun(device, self._result(False, self.refuse) if self.refuse else None)
        return self.run

    def finish_ok(self):
        from transcript_shelf.engine_setup import SetupResult

        self.device = self.run.device  # the switch tells the worker before it ends
        self.run.finish(SetupResult(True, "The speech engine now runs on the processor."))

    def finish_failed(self, words="The new engine could not be used, so it was not installed."):
        from transcript_shelf.engine_setup import SetupResult

        self.run.finish(SetupResult(False, words))


@pytest.fixture
def devices():
    return Devices()


def engine_row(fake, url="https://a.example/2", title="Two", message=ENGINE_WORDS, failure="engine", device="gpu",
               **fields):
    """A failed row as the worker leaves it: its own record says the engine could not be used and on which device."""
    return fake.seed_failed(url, "transcribe", message, title=title, audio="C:/runs/2/a.mp3", failure=failure,
                            attempted_device=device, **fields)


def test_use_the_processor_instead_shows_only_on_an_engine_failure_row_on_the_graphics_card(make_fake, qtbot, fake, box,
                                                                                         devices):
    marked = engine_row(fake, title="Marked")
    same_words = engine_row(fake, url="https://a.example/3", title="Same words", failure="", device="")  # words mean nothing
    other_words = engine_row(fake, url="https://a.example/4", title="Other words", message="Anything at all.")
    on_cpu = engine_row(fake, url="https://a.example/6", title="On the processor", device="cpu")  # not a graphics card failure
    fake.seed_failed("https://a.example/5", "download", "Gone.", title="Download")
    window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 5)
    shown = {needs_texts(r)[1]: r.findChild(QPushButton, "useProcessorButton") is not None for r in needs_rows(window)}
    assert shown == {"Marked": True, "Same words": False, "Other words": True, "On the processor": False,
                     "Download": False}
    row = needs_rows(window)[0]
    use = button(row, "useProcessorButton")
    assert use.text() == "Use the processor instead" and use.accessibleName() == "Use the processor instead for number 1"
    assert [b.objectName() for b in row.findChildren(QPushButton)] == [
        "retryButton", "useProcessorButton", "dropFileButton", "openLinkButton", "clearButton"]
    assert (marked.id, same_words.id, other_words.id, on_cpu.id) == (1, 2, 3, 4)


def test_the_offer_is_read_from_the_row_so_a_restarted_window_still_has_it(make_fake, qtbot, fake, devices):
    """Finding 14: nothing but the row is remembered. A window made new over the same line (a restart) offers it again."""
    engine_row(fake)
    for _ in range(2):  # (the second window knows nothing of the first, nor of any worker)
        window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
        wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
        assert needs_rows(window)[0].findChild(QPushButton, "useProcessorButton") is not None


def test_a_retry_that_fails_another_way_leaves_no_offer_and_an_engine_failure_on_the_processor_gets_none_on_the_card(
        make_fake, qtbot, fake, devices):
    row = engine_row(fake)
    window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    assert fake.retry(row.id) is True  # an ordinary Retry
    fake.fail(fake.next().id, "check", "Some other trouble.")  # and the next attempt fails for another reason
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1 and "Some other trouble." in needs_texts(needs_rows(window)[0]))
    qtbot.wait(60)
    assert needs_rows(window)[0].findChild(QPushButton, "useProcessorButton") is None
    # a processor failure, with the device switched back to the graphics card since: still not offered
    fake.retry(row.id)
    fake.fail(fake.next().id, "transcribe", "The speech engine could not be used on the processor.", "engine", "cpu")
    qtbot.wait(60)
    assert devices.device == "gpu" and needs_rows(window)[0].findChild(QPushButton, "useProcessorButton") is None


def test_no_offer_on_the_processor_or_without_a_switcher(make_fake, qtbot, fake, box, devices):
    engine_row(fake)
    window = make_fake(device_switcher=None)  # nothing to switch with
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    assert needs_rows(window)[0].findChild(QPushButton, "useProcessorButton") is None
    devices.device = "cpu"  # already on the processor: a second failure is an ordinary one
    window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    assert needs_rows(window)[0].findChild(QPushButton, "useProcessorButton") is None


def test_the_offer_goes_when_the_device_changes_under_the_open_window(make_fake, qtbot, fake, box, devices):
    engine_row(fake)
    window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1
             and needs_rows(window)[0].findChild(QPushButton, "useProcessorButton") is not None)
    devices.device = "cpu"  # a switch from Settings finished
    wait_for(qtbot, lambda: needs_rows(window)[0].findChild(QPushButton, "useProcessorButton") is None)


def test_use_the_processor_instead_retries_that_link_once_with_its_audio(make_fake, qtbot, fake, box, devices):
    row = engine_row(fake)
    window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    button(needs_rows(window)[0], "useProcessorButton").click()
    assert devices.started == ["cpu"]
    assert window.replyLine.text() == "› Switching to the processor…"
    assert ("retry", row.id) not in fake.calls  # not before the switch has finished: the engine must be the new one first
    from transcript_shelf.engine_setup import SetupStep

    devices.run.report(SetupStep("packages", "", None, None))
    wait_for(qtbot, lambda: window.replyLine.text() == "› Switching to the processor: installing the engine's packages")
    assert ("retry", row.id) not in fake.calls
    devices.finish_ok()
    wait_for(qtbot, lambda: ("retry", row.id) in fake.calls)
    assert fake.calls.count(("retry", row.id)) == 1  # once
    wait_for(qtbot, lambda: window.replyLine.text() == (
        "› The speech engine now runs on the processor. Back in the line: Two. The kept audio is reused."))
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 1 and needs_rows(window) == [])
    assert fake.snapshot().waiting[0].failure == ""  # the offer is used up with the requeue
    # the worker takes it, and on the processor it fails again: an ordinary failure row, no second offer
    fake.fail(fake.next().id, "transcribe", "The speech engine could not be used on the processor. The audio is kept at: x",
              "engine", "cpu")
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    assert needs_rows(window)[0].findChild(QPushButton, "useProcessorButton") is None
    assert devices.started == ["cpu"]


def test_a_switch_that_fails_retries_nothing_and_says_why(make_fake, qtbot, fake, box, devices):
    row = engine_row(fake)
    window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    button(needs_rows(window)[0], "useProcessorButton").click()
    devices.finish_failed()
    wait_for(qtbot, lambda: window.replyLine.text() == "› The new engine could not be used, so it was not installed.")
    assert window.replyLine.property("kind") == "bad"
    assert ("retry", row.id) not in fake.calls and len(needs_rows(window)) == 1
    assert fake.snapshot().failed[0].failure == "engine"  # it can be offered again


def test_a_switch_refused_because_a_link_runs_is_said_and_nothing_is_touched(make_fake, qtbot, fake, box, devices):
    row = engine_row(fake)
    devices.refuse = "A link is being transcribed. Wait for it to finish, then try again."
    window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    button(needs_rows(window)[0], "useProcessorButton").click()
    wait_for(qtbot, lambda: window.replyLine.text() == "› A link is being transcribed. Wait for it to finish, then try again.")
    assert window.replyLine.property("kind") == "bad" and fake.calls == []
    assert len(needs_rows(window)) == 1 and fake.snapshot().failed[0].id == row.id


def test_a_switch_whose_row_was_cleared_meanwhile_still_ends_in_plain_words(make_fake, qtbot, fake, box, devices):
    row = engine_row(fake)
    window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    button(needs_rows(window)[0], "useProcessorButton").click()
    fake.clear(row.id)  # the person cleared the row while the switch ran
    devices.finish_ok()
    wait_for(qtbot, lambda: window.replyLine.text().startswith("› The speech engine now runs on the processor."))
    assert "That link no longer needs you." in window.replyLine.text()
    assert fake.snapshot().waiting == []  # nothing was retried that was not there


def test_one_switch_at_a_time_from_the_window(make_fake, qtbot, fake, box, devices):
    first = engine_row(fake, title="One")
    engine_row(fake, url="https://a.example/9", title="Nine")
    window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 2)
    button(needs_rows(window)[0], "useProcessorButton").click()
    devices.refuse = "The speech engine is already being changed."
    button(needs_rows(window)[1], "useProcessorButton").click()  # a second press while one is out
    assert devices.started == ["cpu", "cpu"]
    wait_for(qtbot, lambda: window.replyLine.text() == "› The speech engine is already being changed.")
    assert ("retry", first.id) not in fake.calls
    # the first switch is still the one the window follows: when it ends, that link (and only that one) goes back
    devices.run = window._switch_run  # (the refused second press did not replace it)
    devices.finish_ok()
    wait_for(qtbot, lambda: ("retry", first.id) in fake.calls)
    assert [call for call in fake.calls if call[0] == "retry"] == [("retry", first.id)]


def test_a_switch_from_settings_still_running_is_taken_over_and_its_end_is_said(make_fake, qtbot, fake, box, devices):
    from transcript_shelf.engine_setup import SetupResult
    from transcript_shelf.switcher import SwitchRun

    window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
    run = SwitchRun("cpu")
    window.adopt_switch(run)
    wait_for(qtbot, lambda: window.replyLine.text() == "› Switching to the processor…")
    run.finish(SetupResult(True, "The speech engine now runs on the processor."))
    wait_for(qtbot, lambda: window.replyLine.text() == "› The speech engine now runs on the processor.")
    assert fake.calls == []  # a switch from Settings has no link to put back


def test_the_row_with_the_offer_fits_at_the_narrowest_width(make_fake, qtbot, fake, box, devices):
    engine_row(fake)
    window = make_fake(device_switcher=devices, device_of=lambda: devices.device)
    window.resize(400, 700)
    wait_for(qtbot, lambda: len(needs_rows(window)) == 1)
    qtbot.wait(40)
    row = needs_rows(window)[0]
    for name in ("retryButton", "useProcessorButton", "clearButton"):
        found = button(row, name)
        assert found.mapTo(row, found.rect().bottomRight()).x() <= row.width(), name


# ---- Task 22 fix round, finding 6: the reply line's Open note goes through note_path too ---------------------------------

def test_the_reply_lines_open_note_is_refused_when_the_platform_folder_became_a_link_after_the_reply(
        make, qtbot, box, opened, repo):
    from test_repo import make_dir_link

    window = make()
    (repo / "tiktok").mkdir(parents=True)
    note = repo / "tiktok" / "2026-11-19-a.md"
    note.write_text("x", encoding="utf-8")
    box.reply(Reply("ok", "Filed: A title (TikTok)", note))
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    other = repo.parent / "elsewhere"
    other.mkdir()
    (other / "2026-11-19-a.md").write_text("secret", encoding="utf-8")
    note.unlink()
    (repo / "tiktok").rmdir()
    make_dir_link(repo / "tiktok", other)  # replaced by a link after the reply appeared, before the click
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    assert opened == []
    assert window.replyLine.text() == "› That note is not inside the transcripts folder, so it was not opened."


def test_the_reply_lines_open_note_is_refused_when_the_note_became_a_link(make, qtbot, box, opened, repo, monkeypatch):
    window = make()
    (repo / "tiktok").mkdir(parents=True)
    note = repo / "tiktok" / "2026-11-19-a.md"
    note.write_text("x", encoding="utf-8")
    box.reply(Reply("ok", "Filed: A title (TikTok)", note))
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    real = os.path.islink
    monkeypatch.setattr(os.path, "islink", lambda p: Path(p).name == note.name or real(p))  # the system says: a link now
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    assert opened == [] and window.replyLine.text().endswith("so it was not opened.")


def test_a_reply_note_outside_the_transcripts_folder_is_not_opened(make, qtbot, box, opened, repo):
    window = make()
    box.reply(Reply("ok", "Filed: x", repo.parent / "elsewhere" / "a.md"))
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    assert opened == [] and window.replyLine.text() == "› That note is not inside the transcripts folder, so it was not opened."


# ---- the phone inbox and the key reminder (Task 14) --------------------------------------------------------------------
# The window gets an ``InboxChecks`` (the real one, on its own background thread) over a fake GitHub, and the real stored
# line. The key is a value made fresh for each test, in the per-test Credential Manager entry.

LINK_A = "https://vm.tiktok.com/ZMmadeup1/"
LINK_B = "https://www.instagram.com/reel/madeup2/"
INBOX = "owner/inbox"
OFFLINE = "Phone inbox: can't reach GitHub. Trying again in 5 minutes."
REFUSED = "Phone inbox: the laptop key was refused. Make a new one (phone guide, renewing keys)."
UNREACHABLE = f"Phone inbox: the key can't reach {INBOX}. Check the inbox name in settings and the key's permission."
BUSY = "Phone inbox: GitHub isn't answering. Trying again in 5 minutes."


def local(year, month, day, hour=12, minute=0) -> float:
    return time.mktime((year, month, day, hour, minute, 0, 0, 0, -1))


@pytest.fixture
def store(tmp_path):
    found = LineStore(tmp_path / "line.db")
    yield found
    found.close()


@pytest.fixture
def bg():
    thread = Background()
    yield thread
    thread.stop()


class Phone:
    """The phone parts of one test: a fake GitHub, the settings the window reads now, and the checks over them."""

    def __init__(self, store, bg, tmp_path, issues=()):
        self.github = FakeInbox(issues)
        self.settings = make_settings(tmp_path, INBOX)
        self.inbox = InboxChecks(store, lambda: self.settings, submit=bg.submit, github=self.github)

    def idle(self) -> bool:
        return not self.inbox.busy()


@pytest.fixture
def phone(store, bg, tmp_path, canary):
    credential.save(canary)
    return Phone(store, bg, tmp_path, [issue(101, 1, LINK_A)])


@pytest.fixture
def make_phone(qtbot, store, box, clock, wall, opened, tmp_path, repo, phone):
    build = _builder(qtbot, store, box, clock, wall, opened, tmp_path, repo)

    def make(**options):
        options.setdefault("inbox", phone.inbox)
        options.setdefault("settings_now", lambda: phone.settings)
        return build(**options)
    return make


def waiting_urls(store) -> list[str]:
    return [item.url for item in store.snapshot().waiting]


def notice_words(window, key) -> str:
    return label(notice_frame(window, key), "noticeText").text()


def screen_words(window) -> str:
    """Every word the window shows or says on hover, in one string."""
    parts = [w.text() for w in window.findChildren(QLabel)] + [w.text() for w in window.findChildren(QPushButton)]
    parts += [w.toolTip() for w in window.findChildren(QWidget)] + [window.replyLine.text()]
    return "\n".join(parts)


def test_inbox_checked_while_a_link_transcribes(make_phone, qtbot, store, box, clock, phone, tmp_path, monkeypatch):
    """A real worker (the worker's entry point, on its own thread) is held inside a fake transcription on a file the test
    releases at the end. The checks at open and on schedule both add and close their issues before the release: collection
    never waits for work only the worker does."""
    import sys

    from transcript_shelf.progress import finished_reporter, step_reporter
    from transcript_shelf.repo import MARKER
    from transcript_shelf.settings import Settings
    from transcript_shelf.startup import Tools
    from transcript_shelf.worker import Context, worker_loop

    fakes = Path(__file__).parent / "fakes"
    folder, home = tmp_path / "Plain notes", tmp_path / "worker-home"
    folder.mkdir()
    home.mkdir()
    (folder / MARKER).write_bytes(b"")
    started, release = tmp_path / "engine-started", tmp_path / "engine-release"
    monkeypatch.setenv("FAKE_ENGINE_STARTED", str(started))
    monkeypatch.setenv("FAKE_ENGINE_WAIT_FOR", str(release))
    monkeypatch.setenv("FAKE_YTDLP_ID_FROM_URL", "1")
    settings = Settings(transcripts=folder, transcripts_remote="", engine=tmp_path / "engine", ytdlp=tmp_path / "yt-dlp.exe",
                        word_list="Claude Code.", home=home, keep_as="folder")
    tools = Tools(ytdlp=[sys.executable, str(fakes / "fake_ytdlp.py")], engine=[sys.executable, str(fakes / "fake_engine.py")],
                  engine_dir=tmp_path, ffprobe=[sys.executable, str(fakes / "fake_ffprobe.py")])
    ctx = Context(settings, tools, store, lambda: date(2026, 11, 2), step_reporter(box), say=box.say)
    stop = threading.Event()
    worker = threading.Thread(target=worker_loop, args=(ctx, finished_reporter(box)), kwargs={"stop": stop}, daemon=True)
    store.add("https://example.com/v/busy", "")
    worker.start()
    try:
        qtbot.waitUntil(started.exists, timeout=30000)  # the worker is inside the transcription, and stays there
        window = make_phone()
        wait_for(qtbot, lambda: phone.github.closed == [1])  # the check at open
        wait_for(qtbot, phone.idle)  # and read by the window: the five minutes count from here, at this clock
        assert waiting_urls(store) == [LINK_A] and not release.exists()
        phone.github.issues.append(issue(102, 2, LINK_B))
        clock.now = 1000.0 + 299.0
        qtbot.wait(100)
        assert phone.github.closed == [1]  # not yet five minutes
        clock.now = 1000.0 + 300.0
        wait_for(qtbot, lambda: phone.github.closed == [1, 2])  # the scheduled check, with the transcription still held
        assert waiting_urls(store) == [LINK_A, LINK_B] and not release.exists()
        assert store.snapshot().current.url == "https://example.com/v/busy" and box.get() is not None
        assert threading.get_ident() not in phone.github.thread_ids and len(set(phone.github.thread_ids)) == 1
        assert window.isVisible()  # held for the whole test: its timer is what runs the checks
    finally:
        release.write_text("go", encoding="utf-8")  # let the transcription end, and the worker stop
        stop.set()
        worker.join(60)
    assert not worker.is_alive()


def test_a_check_runs_at_open_and_collects_the_shares(make_phone, qtbot, store, phone):
    window = make_phone()
    wait_for(qtbot, lambda: phone.github.closed == [1])
    assert waiting_urls(store) == [LINK_A]
    assert [i.source for i in store.snapshot().waiting] == ["phone"]
    assert "phone" not in window.notices.keys()


@pytest.mark.parametrize("answer, words", [
    (net.NetError("The connection to the server failed."), OFFLINE),
    (response(401, {"message": "Bad credentials"}), REFUSED),
    (response(403, {"message": "Resource not accessible by personal access token"}), UNREACHABLE),
    (response(404, {"message": "Not Found"}), UNREACHABLE),
    (response(500, None), BUSY),
    (response(502, None), BUSY),
    (rate_limited(), BUSY),
    (response(429, {"message": "slow"}), BUSY),
])
def test_401_403_404_5xx_rate_limit_notices(make_phone, qtbot, store, phone, canary, answer, words):
    phone.github.list_answers.append(answer)
    window = make_phone()
    wait_for(qtbot, lambda: "phone" in window.notices.keys())
    assert notice_words(window, "phone") == words
    frame = notice_frame(window, "phone")
    assert frame.property("level") == "WARN" and frame.objectName() == "noticeRow"
    assert notice_button(window, "phone", "noticeFix").text() == "Check now"
    assert waiting_urls(store) == [] and phone.github.closed == []  # the shares stay safe in the inbox
    assert canary not in screen_words(window)
    qtbot.mouseClick(notice_button(window, "phone", "noticeFix"), Qt.MouseButton.LeftButton)  # Check now
    wait_for(qtbot, lambda: "phone" not in window.notices.keys())  # clears on a check that lists
    wait_for(qtbot, lambda: waiting_urls(store) == [LINK_A])
    assert phone.github.closed == [1] and canary not in screen_words(window)


def test_offline_notice_and_retry(make_phone, qtbot, store, clock, phone):
    phone.github.list_answers.append(net.NetError("The connection to the server failed."))
    window = make_phone()
    wait_for(qtbot, lambda: "phone" in window.notices.keys())
    assert notice_words(window, "phone") == OFFLINE
    qtbot.wait(100)
    assert len(phone.github.listing_calls()) == 1  # it waits: "Trying again in 5 minutes"
    clock.now = 1000.0 + 300.0
    wait_for(qtbot, lambda: "phone" not in window.notices.keys() and waiting_urls(store) == [LINK_A])


def test_the_unreachable_notice_names_the_inbox_as_plain_text(make_phone, qtbot, tmp_path, phone):
    phone.settings = make_settings(tmp_path, "owner/in.box_1")
    phone.github.list_answers.append(response(404, {"message": "Not Found"}))
    window = make_phone()
    wait_for(qtbot, lambda: "phone" in window.notices.keys())
    assert "owner/in.box_1" in notice_words(window, "phone")
    assert label(notice_frame(window, "phone"), "noticeText").textFormat() == Qt.TextFormat.PlainText


def test_a_problem_notice_is_replaced_by_the_next_problem_and_cleared_by_a_good_list(make_phone, qtbot, clock, phone):
    phone.github.list_answers += [net.NetError("x"), response(401, None)]
    window = make_phone()
    wait_for(qtbot, lambda: "phone" in window.notices.keys() and notice_words(window, "phone") == OFFLINE)
    clock.now = 1300.0
    wait_for(qtbot, lambda: notice_words(window, "phone") == REFUSED)
    assert window.notices.keys().count("phone") == 1
    clock.now = 1600.0
    wait_for(qtbot, lambda: "phone" not in window.notices.keys())


def test_no_key_no_checks(make_phone, qtbot, store, phone):
    credential.delete()  # no key stored: the phone parts are hidden, and nothing is asked of GitHub
    window = make_phone()
    wait_for(qtbot, phone.idle)
    qtbot.wait(100)
    assert phone.github.calls == []
    assert not [k for k in window.notices.keys() if k.startswith("phone")]
    sincePhone = window.findChild(QFrame, "sincePhone")
    assert sincePhone is None or not sincePhone.isVisibleTo(window)
    assert "from phone" not in window.sinceRest.text()


def test_no_inbox_set_no_checks(make_phone, qtbot, tmp_path, phone):
    phone.settings = make_settings(tmp_path, "")
    window = make_phone()
    qtbot.wait(150)
    assert phone.github.calls == []
    assert not [k for k in window.notices.keys() if k.startswith("phone")]
    assert not window.findChild(QFrame, "sincePhone").isVisibleTo(window)


def test_a_key_that_cannot_be_read_shows_no_notice(make_phone, qtbot, store, bg, phone):
    def broken():
        raise credential.CredentialError(credential.READ_FAILED)
    inbox = InboxChecks(store, lambda: phone.settings, submit=bg.submit, github=phone.github, load_key=broken)
    window = make_phone(inbox=inbox)
    wait_for(qtbot, lambda: not inbox.busy())
    qtbot.wait(100)
    assert phone.github.calls == [] and not [k for k in window.notices.keys() if k.startswith("phone")]


def test_removing_the_inbox_takes_the_phone_parts_away(make_phone, qtbot, tmp_path, clock, phone):
    phone.github.list_answers.append(response(401, None))
    window = make_phone()
    wait_for(qtbot, lambda: "phone" in window.notices.keys())
    wait_for(qtbot, lambda: window.findChild(QFrame, "sincePhone").isVisibleTo(window))
    phone.settings = make_settings(tmp_path, "")  # a Save in Settings; used by the next check
    clock.now = 1300.0
    wait_for(qtbot, lambda: "phone" not in window.notices.keys())
    wait_for(qtbot, lambda: not window.findChild(QFrame, "sincePhone").isVisibleTo(window))


def test_from_phone_count(make_phone, qtbot, store, phone):
    store.add_from_inbox("https://old.invalid/1", 1, INBOX, 1, now=local(2026, 11, 19, 7) - 5000)  # before the last open
    phone.github.issues = [issue(101, 1, LINK_A), issue(102, 2, LINK_B)]
    window = make_phone(last_open=LastOpen(local(2026, 11, 19, 11), "cleanly", NOON))
    wait_for(qtbot, lambda: chip(window, "sincePhone") == ("2", "from phone"))
    assert window.findChild(QFrame, "sincePhone").isVisibleTo(window)
    wait_for(qtbot, lambda: "2 from phone" in window.sinceRest.text())  # the narrow window's line says it too
    assert [c.objectName() for c in window.sinceChips.findChildren(QFrame) if c.objectName().startswith("since")][:2] == [
        "sincePhone", "sinceFiled"]  # in front of the others


def test_from_phone_shows_zero_as_zero_once_there_is_a_route(make_phone, qtbot, phone):
    phone.github.issues = []
    window = make_phone()
    wait_for(qtbot, lambda: chip(window, "sincePhone") == ("0", "from phone"))


def test_from_phone_counts_repeats_of_a_link_already_in_the_line(make_phone, qtbot, store, phone):
    store.add(LINK_A, "")
    window = make_phone(last_open=LastOpen(local(2026, 11, 19, 11), "cleanly", NOON))
    wait_for(qtbot, lambda: chip(window, "sincePhone") == ("1", "from phone"))
    assert waiting_urls(store) == [LINK_A]


def first_check_read(window, qtbot, phone):
    """The check at open has finished and the window has read it (the next one is five minutes after the clock then)."""
    wait_for(qtbot, lambda: len(phone.github.listing_calls()) == 1 and phone.idle())


def next_check(qtbot, clock, phone):
    """Five minutes pass; the next check has run and the window has read it."""
    calls = len(phone.github.listing_calls())
    clock.now += 300.0
    wait_for(qtbot, lambda: len(phone.github.listing_calls()) == calls + 1 and phone.idle())


def phone_keys(window) -> list[str]:
    return [key for key in window.notices.keys() if key.startswith("phone")]


def test_items_with_no_link_are_one_combined_notice_left_open(make_phone, qtbot, store, clock, phone):
    hostile = '<b>x</b><img src="\\\\host\\share\\p.png"> thought'
    phone.github.issues = [issue(101, 9, "a thought", "no link"), issue(102, 7, hostile, "no link")]
    window = make_phone()
    wait_for(qtbot, lambda: "phone:nolink" in window.notices.keys())
    assert notice_words(window, "phone:nolink") == "Phone inbox: items #7 and #9 have no link; close them on GitHub"
    assert phone_keys(window) == ["phone:nolink"]
    assert "<b>" not in screen_words(window) and "host" not in screen_words(window)  # a stranger's words are not shown
    assert phone.github.closed == [] and phone.github.close_calls() == []  # left open


def test_many_items_with_no_link_are_still_one_notice(make_phone, qtbot, clock, phone):
    phone.github.issues = [issue(5000 + n, n, "just a thought") for n in range(1, 61)]
    window = make_phone()
    wait_for(qtbot, lambda: "phone:nolink" in window.notices.keys())
    first_check_read(window, qtbot, phone)
    assert phone_keys(window) == ["phone:nolink"]
    assert notice_words(window, "phone:nolink") == (
        "Phone inbox: items #1, #2, #3 and 57 more have no link; close them on GitHub")
    frames = [f for f in window.notices.findChildren(QFrame) if f.property("noticeKey")]
    assert len(frames) == 1  # one box on the board, however many malformed issues there are
    assert window.addButton.isVisible() and window.nowPanel.isVisible()


def test_a_no_link_notice_follows_the_latest_list_present_absent_present(make_phone, qtbot, clock, phone):
    phone.github.issues = [issue(101, 7, "a thought")]
    window = make_phone()
    wait_for(qtbot, lambda: "phone:nolink" in window.notices.keys())
    phone.github.issues = []  # a short list (or the person closed it on GitHub): it is not there now
    next_check(qtbot, clock, phone)
    assert "phone:nolink" not in window.notices.keys()
    phone.github.issues = [issue(101, 7, "a thought")]  # and it is back, and still needs the person
    next_check(qtbot, clock, phone)
    assert notice_words(window, "phone:nolink") == "Phone inbox: item #7 has no link; close it on GitHub"


def test_a_dismissed_no_link_notice_stays_hidden_for_those_items_and_a_new_one_names_only_itself(make_phone, qtbot, clock,
                                                                                                phone):
    phone.github.issues = [issue(101, 7, "a thought")]
    window = make_phone()
    wait_for(qtbot, lambda: "phone:nolink" in window.notices.keys())
    qtbot.mouseClick(notice_button(window, "phone:nolink", "noticeFix"), Qt.MouseButton.LeftButton)  # Dismiss
    assert "phone:nolink" not in window.notices.keys()
    next_check(qtbot, clock, phone)  # listed again by the check, but the person has seen it
    assert "phone:nolink" not in window.notices.keys()
    phone.github.issues.append(issue(102, 8, "another thought"))  # a new one brings the notice back, naming only itself
    next_check(qtbot, clock, phone)
    assert notice_words(window, "phone:nolink") == "Phone inbox: item #8 has no link; close it on GitHub"
    qtbot.mouseClick(notice_button(window, "phone:nolink", "noticeFix"), Qt.MouseButton.LeftButton)
    phone.github.issues = []  # both gone from one list (a short one) ...
    next_check(qtbot, clock, phone)
    phone.github.issues = [issue(101, 7, "a thought"), issue(102, 8, "another thought")]  # ... and back
    next_check(qtbot, clock, phone)
    assert "phone:nolink" not in window.notices.keys()  # dismissed once: hidden for the whole session
    phone.github.issues.append(issue(103, 9, "a third"))  # only one the person has not seen is said
    next_check(qtbot, clock, phone)
    assert notice_words(window, "phone:nolink") == "Phone inbox: item #9 has no link; close it on GitHub"


def test_dismissing_the_combined_notice_dismisses_only_the_items_it_named(make_phone, qtbot, clock, phone):
    phone.github.issues = [issue(100 + n, n, "just a thought") for n in range(1, 6)]
    window = make_phone()
    wait_for(qtbot, lambda: "phone:nolink" in window.notices.keys())
    assert notice_words(window, "phone:nolink") == "Phone inbox: items #1, #2, #3 and 2 more have no link; close them on GitHub"
    qtbot.mouseClick(notice_button(window, "phone:nolink", "noticeFix"), Qt.MouseButton.LeftButton)  # Dismiss
    assert notice_words(window, "phone:nolink") == "Phone inbox: items #4 and #5 have no link; close them on GitHub"
    qtbot.mouseClick(notice_button(window, "phone:nolink", "noticeFix"), Qt.MouseButton.LeftButton)
    assert "phone:nolink" not in window.notices.keys()
    next_check(qtbot, clock, phone)  # nothing the person has not seen: nothing comes back
    assert "phone:nolink" not in window.notices.keys()


OUTSIDER_ONE = "Phone inbox: item #7 wasn't made by you; it was left open. Close it on GitHub."


def test_issues_not_made_by_you_are_one_combined_notice_and_never_collected(make_phone, qtbot, store, phone):
    hostile = '<b>x</b> https://evil.example/x \\\\host\\share'
    phone.github.issues = [issue(101, 7, hostile, association="NONE"), issue(102, 3, LINK_B, association="CONTRIBUTOR")]
    window = make_phone()
    wait_for(qtbot, lambda: "phone:outsider" in window.notices.keys())
    assert notice_words(window, "phone:outsider") == (
        "Phone inbox: items #3 and #7 weren't made by you; they were left open. Close them on GitHub.")
    assert "<b>" not in screen_words(window) and "evil" not in screen_words(window) and "host" not in screen_words(window)
    assert phone.github.close_calls() == [] and waiting_urls(store) == []  # nothing queued, nothing closed
    assert "phone:nolink" not in window.notices.keys()


def test_one_outsider_item_and_the_dismissal_of_it(make_phone, qtbot, clock, phone):
    phone.github.issues = [issue(101, 7, LINK_A, association="NONE")]
    window = make_phone()
    wait_for(qtbot, lambda: "phone:outsider" in window.notices.keys())
    assert notice_words(window, "phone:outsider") == OUTSIDER_ONE
    qtbot.mouseClick(notice_button(window, "phone:outsider", "noticeFix"), Qt.MouseButton.LeftButton)
    assert "phone:outsider" not in window.notices.keys()
    next_check(qtbot, clock, phone)
    assert "phone:outsider" not in window.notices.keys()  # the person has seen it
    phone.github.issues.append(issue(102, 8, LINK_B, association="NONE"))
    next_check(qtbot, clock, phone)
    assert notice_words(window, "phone:outsider") == "Phone inbox: item #8 wasn't made by you; it was left open. Close it on GitHub."


def test_five_outsider_items_are_dismissed_three_and_then_two(make_phone, qtbot, phone):
    phone.github.issues = [issue(100 + n, n, LINK_A, association="NONE") for n in range(1, 6)]
    window = make_phone()
    wait_for(qtbot, lambda: "phone:outsider" in window.notices.keys())
    assert notice_words(window, "phone:outsider") == (
        "Phone inbox: items #1, #2, #3 and 2 more weren't made by you; they were left open. Close them on GitHub.")
    qtbot.mouseClick(notice_button(window, "phone:outsider", "noticeFix"), Qt.MouseButton.LeftButton)
    assert notice_words(window, "phone:outsider") == (
        "Phone inbox: items #4 and #5 weren't made by you; they were left open. Close them on GitHub.")
    qtbot.mouseClick(notice_button(window, "phone:outsider", "noticeFix"), Qt.MouseButton.LeftButton)
    assert "phone:outsider" not in window.notices.keys()


IDLE_PHONE = "Idle. New shares from your phone start on their own."


def test_a_waiting_row_from_the_phone_says_so_and_a_pasted_one_does_not(make_phone, qtbot, store, phone):
    store.add("https://www.youtube.com/watch?v=pasted", "python")  # pasted: a row as it always was
    window = make_phone()
    wait_for(qtbot, lambda: len(waiting_rows(window)) == 2)
    subs = {waiting_texts(row)[1]: waiting_texts(row)[2] for row in waiting_rows(window)}
    assert subs == {"youtube.com/watch?v=pasted": "YouTube · python", "vm.tiktok.com/ZMmadeup1/": "TikTok · from your phone"}


def test_the_idle_sentence_names_the_phone_while_a_route_exists(make_phone, qtbot, phone):
    window = make_phone()
    wait_for(qtbot, lambda: window.nowDetail.text() == IDLE_PHONE)  # an inbox set and a key stored: checks run


def test_the_idle_sentence_stays_plain_without_a_route(make_phone, qtbot, tmp_path, phone):
    credential.delete()  # no key stored
    window = make_phone()
    wait_for(qtbot, phone.idle)
    qtbot.wait(100)
    assert window.nowDetail.text() == "Idle."
    phone.settings = make_settings(tmp_path, "")  # and no inbox either
    window2 = make_phone()
    qtbot.wait(150)
    assert window2.nowDetail.text() == "Idle." and window.nowDetail.text() == "Idle."


def test_the_idle_sentence_is_the_plain_one_when_a_problem_holds_links_back(make_phone, qtbot, phone):
    window = make_phone(blocked=True)
    wait_for(qtbot, lambda: len(phone.github.listing_calls()) == 1 and phone.idle())
    assert window.nowDetail.text() == "Waiting for the problem above to be fixed."


def test_the_phone_idle_sentence_goes_when_a_link_runs_and_the_route_goes(make_phone, qtbot, tmp_path, clock, box, phone):
    window = make_phone()
    wait_for(qtbot, lambda: window.nowDetail.text() == IDLE_PHONE)
    box.set(Progress("download", 1000.0, None))
    wait_for(qtbot, lambda: window.nowDetail.text() != IDLE_PHONE)  # a running link says its own words
    box.set(None)
    wait_for(qtbot, lambda: window.nowDetail.text() == IDLE_PHONE)
    phone.settings = make_settings(tmp_path, "")  # the inbox is taken out in Settings: the next check sees no route
    clock.now = 1300.0
    wait_for(qtbot, lambda: window.nowDetail.text() == "Idle.")


def test_the_phone_idle_sentence_fits_the_narrowest_window(make_phone, qtbot, phone):
    window = make_phone()
    window.resize(window.minimumWidth(), 700)
    wait_for(qtbot, lambda: window._narrow and window.nowDetail.text() == IDLE_PHONE)
    qtbot.wait(100)
    detail, panel = window.nowDetail, window.nowPanel
    assert detail.isVisible() and detail.width() >= detail.sizeHint().width()  # the whole sentence has its room
    assert detail.mapTo(panel, QPoint(detail.width(), 0)).x() <= panel.width()  # inside the Now panel


def test_a_public_inbox_is_said_and_nothing_is_collected_from_it(make_phone, qtbot, store, phone):
    phone.github.private = False
    window = make_phone()
    wait_for(qtbot, lambda: "phone" in window.notices.keys())
    assert notice_words(window, "phone") == (
        f"Phone inbox: {INBOX} is public, so nothing is collected from it. Make it private on GitHub.")
    assert phone.github.listing_calls() == [] and phone.github.closed == [] and waiting_urls(store) == []
    phone.github.private = True  # made private on GitHub, then Check now
    qtbot.mouseClick(notice_button(window, "phone", "noticeFix"), Qt.MouseButton.LeftButton)
    wait_for(qtbot, lambda: "phone" not in window.notices.keys() and waiting_urls(store) == [LINK_A])


def test_a_key_that_cannot_close_is_said_while_the_shares_are_still_collected(make_phone, qtbot, store, clock, phone):
    phone.github.close_always = response(403, {"message": "Resource not accessible by personal access token"})
    phone.github.issues.append(issue(102, 2, "no link here"))
    window = make_phone()
    wait_for(qtbot, lambda: "phone" in window.notices.keys())
    assert notice_words(window, "phone") == ("Phone inbox: shares were picked up, but GitHub wouldn't close them. Give the "
                                             "laptop key Issues: Read and write.")
    assert waiting_urls(store) == [LINK_A] and "phone:nolink" in window.notices.keys()  # collected, and the rest still said
    phone.github.close_always = None  # the key was given write access
    next_check(qtbot, clock, phone)
    assert "phone" not in window.notices.keys() and phone.github.closed == [1]  # cleared by a check whose closes worked


def test_check_now_runs_a_check_at_once_and_says_so(make_phone, qtbot, clock, phone):
    phone.github.list_answers.append(response(500, None))
    window = make_phone()
    wait_for(qtbot, lambda: "phone" in window.notices.keys())
    qtbot.mouseClick(notice_button(window, "phone", "noticeFix"), Qt.MouseButton.LeftButton)
    assert window.replyLine.text() == "› Checking the phone inbox now."
    wait_for(qtbot, lambda: len(phone.github.listing_calls()) == 2)  # with the clock where it was


def test_check_inbox_now_is_there_for_the_panels(make_phone, qtbot, phone):
    window = make_phone()
    wait_for(qtbot, lambda: len(phone.github.listing_calls()) == 1 and phone.idle())
    window.check_inbox_now()
    wait_for(qtbot, lambda: len(phone.github.listing_calls()) == 2)


def test_never_two_checks_at_a_time(make_phone, qtbot, phone):
    phone.github.block = threading.Event()
    window = make_phone()
    wait_for(qtbot, phone.github.entered.is_set)
    for _ in range(4):
        window.check_inbox_now()  # four requests while one is out
    qtbot.wait(150)
    assert len(phone.github.calls) == 1  # only the first call of the one check, held up
    phone.github.block.set()
    wait_for(qtbot, lambda: len(phone.github.listing_calls()) == 2)  # one more check, not four
    qtbot.wait(150)
    assert len(phone.github.listing_calls()) == 2


def test_a_check_when_the_line_empties(make_phone, qtbot, store, phone):
    phone.github.issues = []
    store.add("https://busy.invalid/1", "")
    running = store.next()
    window = make_phone()
    wait_for(qtbot, lambda: len(phone.github.listing_calls()) == 1 and phone.idle())
    qtbot.wait(100)
    assert len(phone.github.listing_calls()) == 1  # a link running: no more checks until five minutes pass
    phone.github.issues = [issue(101, 1, LINK_B)]
    store.done(running.id)  # the line empties
    wait_for(qtbot, lambda: waiting_urls(store) == [LINK_B])
    assert len(phone.github.listing_calls()) == 2 and window.notices.keys() == []


def test_the_key_is_never_on_the_screen_or_in_the_replies(make_phone, qtbot, clock, phone, canary):
    phone.github.list_answers += [net.NetError("x"), response(401, None), rate_limited(), response(404, None)]
    window = make_phone()
    for number in range(1, 5):  # four checks, each with a problem of its own
        wait_for(qtbot, lambda n=number: len(phone.github.listing_calls()) >= n and phone.idle())
        assert canary not in screen_words(window)
        clock.now += 300.0
    assert canary not in screen_words(window)


# ---- the key reminder -----------------------------------------------------------------------------------------------------

def test_reminder_from_14_days_with_a_renew_button(make_phone, qtbot, tmp_path, wall, phone):
    wall.now = local(2026, 11, 25)
    phone.settings = make_settings(tmp_path, "", keys_expire_on=date(2026, 12, 9))  # no inbox: the reminder shows anyway
    asked = []
    window = make_phone(settings_screen=lambda: asked.append(1))
    assert notice_words(window, "keys") == "Your phone and laptop keys expire on 9 December 2026, in 14 days. Renew both."
    assert notice_button(window, "keys", "noticeFix").text() == "Renew…"
    qtbot.mouseClick(notice_button(window, "keys", "noticeFix"), Qt.MouseButton.LeftButton)
    assert asked == [1]  # opens Settings (straight at its renew page: tests/test_phone_screen.py opens the real one)
    assert window.notices.count("ERROR") == 0  # a reminder is not something that needs you


def test_no_reminder_before_the_14_days_or_without_a_date(make_phone, qtbot, tmp_path, wall, phone):
    wall.now = local(2026, 11, 24)
    phone.settings = make_settings(tmp_path, "", keys_expire_on=date(2026, 12, 9))
    window = make_phone()
    assert "keys" not in window.notices.keys()
    phone.settings = make_settings(tmp_path, "", keys_expire_on=None)
    wall.now = local(2026, 12, 9)
    wait_for(qtbot, lambda: "keys" not in window.notices.keys())


def test_no_reminder_when_the_settings_could_not_be_read(make_phone, wall):
    wall.now = local(2026, 12, 9)
    window = make_phone(inbox=None, settings_now=lambda: None)  # no settings, no phone parts at all
    assert "keys" not in window.notices.keys()


def test_the_reminders_days_follow_the_clock_across_midnight_and_it_goes_when_the_date_is_changed(make_phone, qtbot, tmp_path,
                                                                                                    wall, phone):
    wall.now = local(2026, 12, 7, 23, 59)
    phone.settings = make_settings(tmp_path, "", keys_expire_on=date(2026, 12, 9))
    window = make_phone()
    assert "in 2 days." in notice_words(window, "keys")
    wall.now = local(2026, 12, 8, 0, 1)
    wait_for(qtbot, lambda: "in 1 day." in notice_words(window, "keys"))
    wall.now = local(2026, 12, 10, 0, 1)
    wait_for(qtbot, lambda: "expired on 9 December 2026. Renew both." in notice_words(window, "keys"))
    phone.settings = make_settings(tmp_path, "", keys_expire_on=date(2027, 12, 9))  # renewed: a Save with the new date
    wait_for(qtbot, lambda: "keys" not in window.notices.keys())


def test_the_reminder_shows_in_folder_mode_and_with_the_inbox_set(make_phone, qtbot, tmp_path, wall, phone):
    wall.now = local(2026, 12, 1)
    phone.settings = make_settings(tmp_path, INBOX, keep_as="folder", keys_expire_on=date(2026, 12, 9))
    window = make_phone(keep_as="folder")
    assert "in 8 days." in notice_words(window, "keys")
    wait_for(qtbot, lambda: waiting_urls(window._line) == [LINK_A])  # and collection works in a folder too


def test_a_check_again_leaves_the_phone_notices_alone(make_phone, qtbot, phone):
    phone.github.list_answers.append(response(500, None))
    window = make_phone(recheck=lambda: Recheck([], False, None))
    wait_for(qtbot, lambda: "phone" in window.notices.keys())
    window._check_again()
    assert "phone" in window.notices.keys()


# ---- Task 24, half 1: Read on the filed rows and the reply line ------------------------------------------------------------
# ``captions_store`` is the other half's: the window is given a fake caption lookup, so these run before the two halves join.

def put_note(repo: Path, platform="tiktok", name="2026-11-19-a.md", title="A title") -> str:
    """A real note (the writer's own) in the transcripts folder; its name inside it."""
    from transcript_shelf.download import VideoInfo
    from transcript_shelf.note import render_note
    from transcript_shelf.paragraphs import Paragraph

    info = VideoInfo(platform, "7001", title, "Someone", 61, "https://www.tiktok.com/@someone/video/7001", False)
    (repo / platform).mkdir(parents=True, exist_ok=True)
    (repo / platform / name).write_text(render_note(info, [], [Paragraph(0.0, "hello there")], date(2026, 11, 19), ""),
                                        encoding="utf-8")
    return f"{platform}/{name}"


def filed_with_captions(filing_id=None, captions=None, **fields) -> SimpleNamespace:
    row = filed(**fields)
    row.filing_id, row.captions = filing_id, captions
    return row


def read_button(row) -> QPushButton:
    return button(row, "readNoteButton")


def where_x(widget, parent) -> int:
    return widget.mapTo(parent, QPoint(0, 0)).x()


def test_every_filed_row_and_a_reply_with_a_note_have_read_beside_open_note(make_fake, qtbot, fake, box, repo):
    rel = put_note(repo)
    fake.filed_rows.append(filed("A title", rel=rel))
    window = make_fake()
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    row = rows(window)[0]
    read, open_note = read_button(row), button(row, "openNoteButton")
    assert read.text() == "Read" and read.accessibleName() == "Read: A title"
    assert read.isEnabled() and where_x(open_note, row) < where_x(read, row)  # Open note stays first outside folder mode
    assert open_note.property("tone") is None and read.property("tone") is None
    box.reply(Reply("ok", "Filed: A title (TikTok)", repo / rel))
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    assert window.readButton.text() == "Read" and window.readButton.isVisible()
    assert window.replyButton.text() == "Open note" and window.replyButton.property("tone") == "accent"
    assert where_x(window.replyButton, window.replyRow) < where_x(window.readButton, window.replyRow)
    assert window.readButton.property("tone") != "accent"
    box.reply(Reply("plain", "Backup up to date."))  # a reply with no note has neither
    wait_for(qtbot, lambda: not window.replyButton.isVisible())
    assert not window.readButton.isVisible()


def test_in_folder_mode_read_is_the_reply_lines_main_button(make_fake, qtbot, fake, box, repo):
    rel = put_note(repo)
    fake.filed_rows.append(filed("A title", rel=rel))
    window = make_fake(keep_as="folder")
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    box.reply(Reply("ok", "Filed: A title (TikTok)", repo / rel))
    wait_for(qtbot, lambda: window.readButton.isVisible())
    assert window.readButton.property("tone") == "accent" and window.replyButton.property("tone") != "accent"
    assert where_x(window.readButton, window.replyRow) < where_x(window.replyButton, window.replyRow)
    assert window.replyButton.text() == "Open note" and window.replyButton.isVisible()  # still there, beside it
    row = rows(window)[0]
    assert where_x(read_button(row), row) < where_x(button(row, "openNoteButton"), row)
    assert read_button(row).property("tone") == "accent"
    box.reply(deleted_reply())  # a refusal's one button is still File it anyway, in the accent colour
    wait_for(qtbot, lambda: window.replyButton.text() == "File it anyway")
    assert window.replyButton.property("tone") == "accent" and not window.readButton.isVisible()


def test_read_takes_the_place_of_the_board_and_the_line_keeps_running(make_fake, qtbot, fake, box, repo, opened):
    rel = put_note(repo)
    fake.filed_rows.append(filed("A title", rel=rel))
    window = make_fake()
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    assert window._read_page is None
    qtbot.mouseClick(read_button(rows(window)[0]), Qt.MouseButton.LeftButton)
    page = window._read_page
    assert page is not None and window._stack.currentWidget() is page
    assert page.titleLabel.text() == "A title" and "hello there" in page.textView.toPlainText()
    fake.seed(LINK)  # the line goes on behind it
    wait_for(qtbot, lambda: len(window.waitingList.findChildren(QFrame, "waitingRow")) == 1)
    page.openButton.click()
    assert opened == [repo / rel]  # the window's own opener, through note_path
    qtbot.mouseClick(page.backButton, Qt.MouseButton.LeftButton)
    assert window._read_page is None and window._stack.currentIndex() == 0
    assert window._stack.count() == 1  # the page is gone, not hidden
    qtbot.mouseClick(read_button(rows(window)[0]), Qt.MouseButton.LeftButton)  # and it opens again, as a fresh one
    assert window._read_page is not None and window._read_page is not page


def test_the_reply_lines_read_opens_the_note_with_the_replys_filing_id_and_captions(make_fake, qtbot, box, repo, tmp_path):
    rel = put_note(repo)
    asked = []
    kept = tmp_path / "home" / "captions" / "9.srt"

    def caption_file(home, filing_id):
        asked.append((home, filing_id))
        return kept

    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"1\r\n")
    window = make_fake(caption_file=caption_file)
    box.reply(Reply("ok", "Filed: A title (TikTok)", repo / rel, filing_id=9, captions="kept"))
    wait_for(qtbot, lambda: window.readButton.isVisible())
    qtbot.mouseClick(window.readButton, Qt.MouseButton.LeftButton)
    page = window._read_page
    assert page is not None
    assert asked == [(tmp_path / "home", 9)]
    assert page.saveSubsButton.isEnabled()  # kept, and its file is there
    qtbot.mouseClick(page.backButton, Qt.MouseButton.LeftButton)
    box.reply(Reply("ok", "Filed: Again (TikTok)", repo / rel))  # an older kind of reply: nothing about captions
    wait_for(qtbot, lambda: window.replyLine.text() == "› Filed: Again (TikTok)")
    qtbot.mouseClick(window.readButton, Qt.MouseButton.LeftButton)
    page = window._read_page
    assert page is not None and not page.saveSubsButton.isEnabled()
    assert page.subsNote.text() == "Subtitles are kept for transcripts made from version 0.2 on"
    assert asked == [(tmp_path / "home", 9)]  # nothing to look up for a filing that never kept captions


def test_a_duplicates_reply_reads_the_note_with_no_subtitles_button(make_fake, qtbot, box, repo):
    """A duplicate's reply carries ``captions="none"`` and no filing id: Read shows the note, and Save subtitles is not there."""
    rel = put_note(repo)
    asked = []
    window = make_fake(caption_file=lambda home, filing_id: asked.append(filing_id))
    box.reply(Reply("plain", "Already filed: A title (TikTok)", repo / rel, filing_id=None, captions="none"))
    wait_for(qtbot, lambda: window.readButton.isVisible())
    qtbot.mouseClick(window.readButton, Qt.MouseButton.LeftButton)
    page = window._read_page
    assert page is not None and "hello there" in page.textView.toPlainText()
    assert page.saveSubsButton.isHidden() and page.subsNote.isHidden() and asked == []
    assert page.copyButton.isEnabled() and page.saveTextButton.isEnabled()


def test_a_filed_rows_read_uses_its_own_filing_id_and_captions(make_fake, qtbot, fake, repo, tmp_path):
    first, second = put_note(repo, name="2026-11-19-a.md"), put_note(repo, name="2026-11-19-b.md", title="Second")
    fake.filed_rows += [filed_with_captions(4, "kept", title="First", rel=first, at=NOON),
                        filed_with_captions(5, "failed", title="Second", rel=second, at=NOON - 1)]
    asked = []
    window = make_fake(caption_file=lambda home, filing_id: asked.append(filing_id) or (tmp_path / "x.srt"))
    wait_for(qtbot, lambda: len(rows(window)) == 2)
    qtbot.mouseClick(read_button(rows(window)[1]), Qt.MouseButton.LeftButton)
    page = window._read_page
    assert page.titleLabel.text() == "Second" and not page.saveSubsButton.isEnabled()
    assert page.subsNote.text() == "No subtitles were kept for this transcript" and asked == []
    qtbot.mouseClick(page.backButton, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(read_button(rows(window)[0]), Qt.MouseButton.LeftButton)
    assert asked == [4]


def test_row_from_other_folder_disables_read(make_fake, qtbot, fake, opened, repo):
    from transcript_shelf.line import folder_key

    here, there, legacy = (put_note(repo, name=f"2026-11-19-{n}.md") for n in "abc")
    fake.filed_rows += [filed("Here", rel=here, folder=folder_key(repo), at=NOON),
                        filed("There", rel=there, folder=folder_key(repo.parent / "Old"), at=NOON - 1),
                        filed("Legacy", rel=legacy, folder=None, at=NOON - 2)]
    window = make_fake()
    wait_for(qtbot, lambda: len(rows(window)) == 3)
    by_name = {b.accessibleName(): b for b in window.filedList.findChildren(QPushButton, "readNoteButton")}
    assert set(by_name) == {"Read: Here", "Read: There", "Read: Legacy"}
    assert not by_name["Read: There"].isEnabled() and by_name["Read: There"].toolTip() == "Filed in another transcripts folder"
    for name in ("Read: Here", "Read: Legacy"):  # this folder's own, and a row from before folders were recorded
        assert by_name[name].isEnabled() and by_name[name].toolTip() == ""
    qtbot.mouseClick(by_name["Read: There"], Qt.MouseButton.LeftButton)
    window._read_filed_note(there, folder_key(repo.parent / "Old"), None, None)  # and not through any other way in
    assert window._read_page is None
    qtbot.mouseClick(by_name["Read: Here"], Qt.MouseButton.LeftButton)
    assert window._read_page is not None


def test_a_check_again_that_finds_the_mode_changed_reorders_the_rows_buttons(make_fake, qtbot, fake, repo):
    fake.filed_rows.append(filed("A title", rel=put_note(repo)))
    window = make_fake()
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    assert read_button(rows(window)[0]).property("tone") is None
    window._recheck = lambda: Recheck([], False, repo, keep_as="folder")
    window._check_again()
    wait_for(qtbot, lambda: read_button(rows(window)[0]).property("tone") == "accent")
    row = rows(window)[0]
    assert where_x(read_button(row), row) < where_x(button(row, "openNoteButton"), row)


def test_a_read_button_stays_off_until_the_folder_it_was_filed_in_is_current(make_fake, qtbot, fake, repo):
    from transcript_shelf.line import folder_key

    other = repo.parent / "Other"
    fake.filed_rows.append(filed("Moved", rel=put_note(repo), folder=folder_key(other)))
    window = make_fake(repo=repo)
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    assert not read_button(rows(window)[0]).isEnabled()
    window._recheck = lambda: Recheck([], False, other)
    window._check_again()
    wait_for(qtbot, lambda: read_button(rows(window)[0]).isEnabled())


@pytest.mark.parametrize("rel", ["../outside.md", "youtube/../../outside.md", "youtube\\x.md", "unknown/x.md", "x.md",
                                 "youtube/a:b.md", "/youtube/x.md"])
def test_read_and_open_go_through_note_path(make_fake, qtbot, fake, opened, repo, rel):
    """A stored path that is not a note path is refused by Read in the same words as Open note, and nothing is shown."""
    fake.filed_rows.append(filed("Odd", rel=rel))
    window = make_fake()
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    qtbot.mouseClick(read_button(rows(window)[0]), Qt.MouseButton.LeftButton)
    assert window._read_page is None and opened == []
    assert window.replyLine.text() == "› That note is not inside the transcripts folder, so it was not opened."
    assert window.replyLine.property("kind") == "bad"


def test_read_refuses_a_note_behind_a_link_and_a_reply_whose_folder_became_a_link(make_fake, qtbot, fake, box, opened, repo,
                                                                                  tmp_path):
    from test_repo import make_dir_link

    rel = put_note(repo, "youtube", "2026-11-19-a.md")
    window = make_fake()
    box.reply(Reply("ok", "Filed: A title (YouTube)", repo / rel))
    wait_for(qtbot, lambda: window.readButton.isVisible())
    other = repo.parent / "elsewhere"
    other.mkdir()
    (other / "2026-11-19-a.md").write_text("secret", encoding="utf-8")
    (repo / rel).unlink()
    (repo / "youtube").rmdir()
    make_dir_link(repo / "youtube", other)  # replaced by a link after the reply appeared, before the click
    qtbot.mouseClick(window.readButton, Qt.MouseButton.LeftButton)
    assert window._read_page is None and opened == []
    assert window.replyLine.text() == "› That note is not inside the transcripts folder, so it was not opened."
    fake.filed_rows.append(filed("Behind a link", rel=rel))
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    qtbot.mouseClick(read_button(rows(window)[0]), Qt.MouseButton.LeftButton)
    assert window._read_page is None and opened == []


def test_a_reply_note_outside_the_transcripts_folder_is_not_read(make_fake, qtbot, box, opened, repo):
    window = make_fake()
    box.reply(Reply("ok", "Filed: x", repo.parent / "elsewhere" / "a.md"))
    wait_for(qtbot, lambda: window.readButton.isVisible())
    qtbot.mouseClick(window.readButton, Qt.MouseButton.LeftButton)
    assert window._read_page is None and opened == []
    assert window.replyLine.text() == "› That note is not inside the transcripts folder, so it was not opened."


def test_no_read_when_there_is_no_transcripts_folder(make_fake, qtbot, fake, box, repo):
    fake.filed_rows.append(filed("A title", rel="tiktok/2026-11-19-a.md"))
    window = make_fake(repo=None)
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    assert read_button(rows(window)[0]).isHidden()  # nothing to read it in, as for Open note
    box.reply(Reply("ok", "Filed: x", Path("tiktok/2026-11-19-a.md")))
    wait_for(qtbot, lambda: window.replyRow.isVisible())
    assert not window.readButton.isVisible()


def test_the_read_panel_follows_the_windows_narrow_layout(make_fake, qtbot, fake, repo):
    from PySide6.QtWidgets import QBoxLayout

    fake.filed_rows.append(filed("A title", rel=put_note(repo)))
    window = make_fake()
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    window.resize(1040, 760)
    qtbot.mouseClick(read_button(rows(window)[0]), Qt.MouseButton.LeftButton)
    page = window._read_page
    assert page.body_direction() == QBoxLayout.Direction.LeftToRight
    window.resize(480, 760)
    wait_for(qtbot, lambda: page.body_direction() == QBoxLayout.Direction.TopToBottom)
    window.resize(1040, 760)
    wait_for(qtbot, lambda: page.body_direction() == QBoxLayout.Direction.LeftToRight)
    qtbot.mouseClick(page.backButton, Qt.MouseButton.LeftButton)
    window.resize(480, 760)
    qtbot.mouseClick(read_button(rows(window)[0]), Qt.MouseButton.LeftButton)  # opened while narrow: narrow from the start
    assert window._read_page.body_direction() == QBoxLayout.Direction.TopToBottom


@pytest.mark.parametrize("narrow", [False, True])
def test_a_needs_you_notification_closes_the_read_panel_first(make_fake, qtbot, fake, repo, narrow):
    """The notification promises the failure under Needs you: it must be on screen, not behind Read."""
    fake.seed_failed(LINK, "download", "The site refused the download.")
    fake.filed_rows.append(filed("A title", rel=put_note(repo)))
    window = make_fake()
    window.resize(480 if narrow else 1040, 760)
    wait_for(qtbot, lambda: len(rows(window)) == 1 and len(needs_rows(window)) == 1)
    if narrow:
        window._select_tab("filed")
    qtbot.mouseClick(read_button(rows(window)[0]), Qt.MouseButton.LeftButton)
    assert window._read_page is not None and window._stack.currentWidget() is window._read_page
    window.hide()  # as when it sits in the tray
    window.open_at("needs")
    assert window._read_page is None and window._stack.currentIndex() == 0 and window._stack.count() == 1
    assert window.isVisible() and needs_rows(window)[0].isVisibleTo(window)


@pytest.mark.parametrize("narrow", [False, True])
def test_a_board_notification_closes_the_read_panel_first_too(make_fake, qtbot, fake, repo, narrow):
    """A filed or failed link's notice (target ``board``) is on the board, not behind the note being read; unlike a Needs you
    notice it leaves the list and tab as they are."""
    fake.filed_rows.append(filed("A title", rel=put_note(repo)))
    window = make_fake()
    window.resize(480 if narrow else 1040, 760)
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    if narrow:
        window._select_tab("filed")
    qtbot.mouseClick(read_button(rows(window)[0]), Qt.MouseButton.LeftButton)
    assert window._read_page is not None and window._stack.currentWidget() is window._read_page
    window.hide()  # as when it sits in the tray
    window.open_at("board")
    assert window._read_page is None and window._stack.currentIndex() == 0 and window._stack.count() == 1
    assert window.isVisible() and rows(window)[0].isVisibleTo(window)  # the board is what is on screen now
    if narrow:
        assert window._tab == "filed"  # the tab the person was on is not changed by a board notice
    window.open_at("board")  # and with no panel open there is nothing to close and nothing to break
    assert window._read_page is None and window._stack.currentIndex() == 0


def test_a_notification_with_no_read_panel_open_only_shows_the_window(make_fake, qtbot, fake, repo):
    fake.filed_rows.append(filed("A title", rel=put_note(repo)))
    window = make_fake()
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    window.hide()
    window.open_at("board")
    assert window.isVisible() and window._read_page is None


def test_read_is_not_opened_over_the_settings_screen(make_fake, qtbot, fake, repo):
    from PySide6.QtCore import Signal

    class Settings(QWidget):
        leave = Signal(str)

        def confirm_leave(self) -> bool:
            return True

    fake.filed_rows.append(filed("A title", rel=put_note(repo)))
    screen = Settings()
    window = make_fake(settings_screen=lambda: screen)
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    window._open_settings()
    window._read_filed_note("tiktok/2026-11-19-a.md", None, None, None)
    assert window._read_page is None


# ---- deleting a note from a study library, and bringing it back (real git, a real line on disk) ---------------------------

def _library_of_one(tmp_path, store):
    """A library with git and one committed note, filed today as the board knows it; its name and the repo."""
    from test_commit import make_repo
    from test_delete import file_it

    from transcript_shelf.line import FiledNote, folder_key

    library = make_repo(tmp_path / "library")
    rel = file_it(library)
    store.add("https://www.youtube.com/watch?v=abc123", "")
    store.done(store.next().id, FiledNote(rel, "How to tie a bowline knot", "youtube", ("knots",), NOON - 60,
                                          folder_key(library)))
    return library, rel


@pytest.fixture
def library(tmp_path, store):
    return _library_of_one(tmp_path, store)


@pytest.fixture
def make_library(qtbot, store, box, clock, wall, opened, tmp_path, library):
    """A window on the library, its line on disk, and the question answered Delete (a test that wants another answer sets it)."""
    from transcript_shelf import read_screen

    answers = {"delete": True, "asked": []}

    def ask(parent, prompt):
        answers["asked"].append(prompt)
        return answers["delete"]

    patch = pytest.MonkeyPatch()
    patch.setattr(read_screen, "ask_delete", ask)
    # Real git runs behind these windows (a few calls for each delete), and a machine busy with the rest of the suite takes
    # well over the usual 3 seconds to answer: a wait here is as long as the work can take, never the time it is held to.
    real_wait = qtbot.waitUntil
    patch.setattr(qtbot, "waitUntil", lambda callback, *, timeout=5000, **kwargs: real_wait(
        callback, timeout=max(timeout, 60_000), **kwargs))
    build = _builder(qtbot, store, box, clock, wall, opened, tmp_path, library[0])
    build.answers = answers
    yield build
    patch.undo()


def _read_the_note(window, qtbot):
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    qtbot.mouseClick(read_button(rows(window)[0]), Qt.MouseButton.LeftButton)
    page = window._read_page
    assert page is not None
    return page


def _delete_it(window, qtbot):
    page = _read_the_note(window, qtbot)
    page.findChild(QPushButton, "deleteNote").click()
    wait_for(qtbot, lambda: window._read_page is None)


def test_the_board_drops_the_row_and_says_deleted(make_library, qtbot, library, store):
    repo, rel = library
    window = make_library()
    _delete_it(window, qtbot)
    assert not (repo / rel).exists() and store.filed_today(NOON) == []
    wait_for(qtbot, lambda: len(rows(window)) == 0 and window.filedHeader.text() == "FILED TODAY 0")
    assert window.replyLine.text() == "› Deleted: How to tie a bowline knot."
    assert window.bringButton.isVisible() and window.bringButton.text() == "Bring it back"
    assert not window.replyButton.isVisible() and not window.readButton.isVisible()
    assert window._stack.currentIndex() == 0 and window._stack.count() == 1  # the panel is gone, not hidden
    assert not (repo / rel).exists() and find_in_list(repo)  # one commit with the list, the note kept in the history


def find_in_list(repo) -> bool:
    from transcript_shelf.deleted import find_deleted

    return find_deleted(repo, "youtube", "abc123") is not None


def test_after_a_delete_the_worker_is_asked_to_push(make_library, qtbot, box):
    window = make_library()
    _delete_it(window, qtbot)
    assert box.take_push_request() is True  # the worker pushes, as Try now does...
    assert box.take_backup_request() is False  # ...but it is not Try now: nothing it says reaches the reply line
    assert box.take_push_request() is False  # once


def test_the_deleted_reply_survives_later_plain_replies_and_the_push_after_a_delete_is_silent(make_library, qtbot, box):
    window = make_library()
    _delete_it(window, qtbot)
    deleted_line = "› Deleted: How to tie a bowline knot."
    box.say("commit: something said later")  # a batch's or a backup's line
    box.reply(Reply("ok", "Filed: Another (YouTube)"))
    qtbot.wait(120)  # several polls
    assert window.replyLine.text() == deleted_line and window.bringButton.isVisible()
    window.addBox.setText(LINK)  # the person's own next action replaces it...
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)
    wait_for(qtbot, lambda: window.replyLine.text() != deleted_line)
    assert not window.bringButton.isVisible()
    box.say("a later plain reply")  # ...and from then on plain replies show again
    wait_for(qtbot, lambda: window.replyLine.text() == "› a later plain reply")
    assert box.take_backup_request() is False  # nothing here pressed Try now: the push after a delete says nothing


def test_bring_it_back_restores_the_note_and_says_so(make_library, qtbot, library, box, store):
    repo, rel = library
    window = make_library()
    _delete_it(window, qtbot)
    qtbot.mouseClick(window.bringButton, Qt.MouseButton.LeftButton)
    wait_for(qtbot, lambda: window.replyLine.text() == "› Brought back: How to tie a bowline knot.")
    assert (repo / rel).is_file() and not find_in_list(repo)
    assert not window.bringButton.isVisible() and window.readButton.isVisible()  # it can be read straight away
    assert box.take_push_request() is True
    # H1: the note is on the board again, as it was (the row that went comes back with its own time)
    wait_for(qtbot, lambda: len(rows(window)) == 1 and window.filedHeader.text() == "FILED TODAY 1")
    assert row_texts(rows(window)[0])[0] == "How to tie a bowline knot"
    assert [row.rel for row in store.filed_today(NOON)] == [rel] and store.filed_today(NOON)[0].filed_at == NOON - 60


def test_a_failed_bring_back_keeps_its_button_to_try_again(make_library, qtbot, library):
    from test_commit import git

    repo, rel = library
    window = make_library()
    _delete_it(window, qtbot)
    git(repo, "checkout", "-q", "-b", "scratch")  # not on the main branch: the bring back is refused
    qtbot.mouseClick(window.bringButton, Qt.MouseButton.LeftButton)
    wait_for(qtbot, lambda: window.replyLine.text().startswith("› Not brought back: the library is in the middle"))
    assert window.bringButton.isVisible() and window.bringButton.text() == "Bring it back"  # something to try again with
    git(repo, "checkout", "-q", "main")
    qtbot.mouseClick(window.bringButton, Qt.MouseButton.LeftButton)
    wait_for(qtbot, lambda: window.replyLine.text() == "› Brought back: How to tie a bowline knot.")
    assert (repo / rel).is_file()
    # a link pasted again: the same, with Bring back my note
    from transcript_shelf import commit

    assert commit.delete_note(repo, rel, home=repo.parent / "home").ok
    _refusal(window._box)
    wait_for(qtbot, lambda: window.bringButton.isVisible() and window.bringButton.text() == "Bring back my note")
    git(repo, "checkout", "-q", "-b", "other")
    qtbot.mouseClick(window.bringButton, Qt.MouseButton.LeftButton)
    wait_for(qtbot, lambda: window.replyLine.text().startswith("› Not brought back: the library is in the middle"))
    assert window.bringButton.isVisible() and window.bringButton.text() == "Bring back my note"
    # File it anyway was offered beside it before the press, and still is
    assert window.replyButton.isVisible() and window.replyButton.text() == "File it anyway"
    assert window.replyButton.property("tone") == "plain"


def test_a_delete_still_running_when_read_closes_still_ends_on_the_board(make_library, qtbot, library, box):
    from transcript_shelf import commit

    repo, rel = library
    window = make_library()
    page = _read_the_note(window, qtbot)
    footer = page.findChild(QLabel, "readFooterText")
    with commit.git_lock():  # a push holds the lock, and the delete waits for it
        page.findChild(QPushButton, "deleteNote").click()
        wait_for(qtbot, lambda: footer.text() == "Deleting…")
        window.open_at("board")  # a click on a tray notice closes Read
        assert window._read_page is None and (repo / rel).is_file()
    wait_for(qtbot, lambda: window.replyLine.text() == "› Deleted: How to tie a bowline knot.")
    assert window.bringButton.isVisible() and window.bringButton.text() == "Bring it back"  # the way back is still offered
    wait_for(qtbot, lambda: len(rows(window)) == 0 and window.filedHeader.text() == "FILED TODAY 0")
    assert not (repo / rel).exists() and box.take_push_request() is True


def test_delete_runs_off_the_window_thread_and_says_deleting(make_library, qtbot, library, monkeypatch):
    from transcript_shelf import commit

    repo, rel = library
    threads = []
    real = commit.delete_note

    def recording(*args, **kwargs):
        threads.append(threading.current_thread())
        return real(*args, **kwargs)

    monkeypatch.setattr(commit, "delete_note", recording)
    window = make_library()
    page = _read_the_note(window, qtbot)
    footer = page.findChild(QLabel, "readFooterText")
    with commit.git_lock():  # a slow push holds the library's one git lock
        page.findChild(QPushButton, "deleteNote").click()
        wait_for(qtbot, lambda: footer.text() == "Deleting…")
        qtbot.wait(300)  # the window goes on answering: it can still be typed in, and the note is still there
        window.addBox.setText("typing still works")
        assert window.addBox.text() == "typing still works" and (repo / rel).is_file()
        assert window._read_page is page and footer.text() == "Deleting…"
        assert threads and all(thread is not threading.main_thread() for thread in threads)  # it waits on its own thread
    wait_for(qtbot, lambda: window._read_page is None)
    assert len(threads) == 1 and not (repo / rel).exists()


def test_a_cancelled_question_deletes_nothing_on_the_board_either(make_library, qtbot, library):
    repo, rel = library
    window = make_library()
    make_library.answers["delete"] = False
    page = _read_the_note(window, qtbot)
    page.findChild(QPushButton, "deleteNote").click()
    wait_for(qtbot, lambda: len(make_library.answers["asked"]) == 1)
    qtbot.wait(100)
    assert (repo / rel).is_file() and window._read_page is page and len(rows(window)) == 1


def test_a_refusal_keeps_the_panel_open_and_shows_the_reason(make_library, qtbot, library):
    from test_commit import git

    repo, rel = library
    git(repo, "checkout", "-q", "-b", "scratch")  # not on the main branch
    window = make_library()
    page = _read_the_note(window, qtbot)
    page.findChild(QPushButton, "deleteNote").click()
    footer = page.findChild(QLabel, "readFooterText")
    wait_for(qtbot, lambda: footer.text().startswith("Not deleted: the library is in the middle of a merge"))
    assert window._read_page is page and (repo / rel).is_file() and len(rows(window)) == 1
    assert window.replyLine.text().startswith("› Not deleted: ")  # also where the person lands after ‹ Board


# ---- hand changes, with no Claude: Finish deleting, Bring it back, Save my edit (real git, a real line on disk) -------------------

def _more_notes(repo, count, first=1):
    from test_delete import file_it

    return [file_it(repo, video_id=f"hand{n}", title=f"Hand note {n}") for n in range(first, first + count)]


def _scan_into(box, repo, store=None):
    """What the worker's look would hand the window, read now (a window under test has no worker)."""
    from transcript_shelf import commit as library_commit

    pending = store.outbox_pending() if store is not None else ()
    box.set_hand_changes(library_commit.hand_changes(repo, pending=pending))


def _click(qtbot, window, key, name):
    qtbot.mouseClick(notice_button(window, key, name), Qt.MouseButton.LeftButton)


def test_finish_deleting_from_the_notice_commits_it_and_the_notice_goes(make_library, qtbot, library, box, store):
    from test_delete import committed_paths, subjects

    repo, rel = library
    (other,) = _more_notes(repo, 1)
    (repo / rel).unlink()
    (repo / other).unlink()
    window = make_library()
    _scan_into(box, repo)
    wait_for(qtbot, lambda: "hand_deleted" in window.notices.keys())
    _click(qtbot, window, "hand_deleted", "noticeFix")  # Finish deleting
    wait_for(qtbot, lambda: window.replyLine.text() == "› Finished deleting 2 notes.")
    wait_for(qtbot, lambda: "hand_deleted" not in window.notices.keys())  # the next look finds nothing: the notice is gone
    assert subjects(repo, 1) == ["transcripts: delete"] and committed_paths(repo) == sorted([rel, other, "deleted.json"])
    assert find_in_list(repo) and store.filed_today(NOON) == []  # on the list; the note's row left the board
    wait_for(qtbot, lambda: len(rows(window)) == 0)
    assert box.take_push_request() is True and box.take_backup_request() is False  # sent, saying nothing


def test_the_notice_buttons_act_on_five_named_notes_and_the_rest_come_next_in_the_window(make_library, qtbot, library, box):
    from test_delete import committed_paths

    repo, rel = library
    more = _more_notes(repo, 7)
    for each in (rel, *more):
        (repo / each).unlink()
    window = make_library()
    _scan_into(box, repo)
    wait_for(qtbot, lambda: "hand_deleted" in window.notices.keys())
    text = label(notice_frame(window, "hand_deleted"), "noticeText").text()
    assert text.startswith("8 notes were deleted outside the app:") and "3 more after these." in text
    named = window.notices._shown["hand_deleted"][0].paths
    assert len(named) == 5
    _click(qtbot, window, "hand_deleted", "noticeFix")
    wait_for(qtbot, lambda: label(notice_frame(window, "hand_deleted"), "noticeText").text().startswith("3 notes were"))
    assert committed_paths(repo) == sorted([*named, "deleted.json"])  # the five, and the list: nothing else
    assert "more after these" not in label(notice_frame(window, "hand_deleted"), "noticeText").text()
    _click(qtbot, window, "hand_deleted", "noticeOther")  # Bring them back: the three that were next
    wait_for(qtbot, lambda: "hand_deleted" not in window.notices.keys())
    assert window.replyLine.text() == "› Brought back 3 notes."


def test_bring_it_back_from_the_notice_restores_the_note_as_last_saved_and_commits_nothing(make_library, qtbot, library,
                                                                                         box):
    from test_commit import git, head

    repo, rel = library
    saved = (repo / rel).read_bytes()
    (repo / rel).unlink()
    before = head(repo)
    window = make_library()
    _scan_into(box, repo)
    wait_for(qtbot, lambda: "hand_deleted" in window.notices.keys())
    _click(qtbot, window, "hand_deleted", "noticeOther")  # Bring it back
    wait_for(qtbot, lambda: window.replyLine.text() == "› Brought back: How to tie a bowline knot.")
    wait_for(qtbot, lambda: "hand_deleted" not in window.notices.keys())
    assert (repo / rel).read_bytes() == saved and head(repo) == before and git(repo, "status", "--porcelain").stdout == ""
    assert not find_in_list(repo) and box.take_push_request() is False  # nothing was committed: nothing to send


def test_save_my_edit_and_save_it_commit_only_what_their_notice_names(make_library, qtbot, library, box):
    from test_delete import add_tag, committed_paths, file_it, subjects

    repo, rel = library
    add_tag(repo / rel, "mine")
    new = file_it(repo, committed=False, video_id="byhand", title="Made in Obsidian")
    window = make_library()
    _scan_into(box, repo)
    wait_for(qtbot, lambda: {"hand_edited", "hand_added"} <= set(window.notices.keys()))
    _click(qtbot, window, "hand_edited", "noticeFix")  # Save my edit
    wait_for(qtbot, lambda: window.replyLine.text() == "› Saved your edit.")
    wait_for(qtbot, lambda: "hand_edited" not in window.notices.keys())
    assert committed_paths(repo) == [rel] and subjects(repo, 1) == ["transcripts: save an edit"]
    assert "hand_added" in window.notices.keys() and not (committed_paths(repo) == [new])  # the other notice is not acted on
    assert box.take_push_request() is True
    _click(qtbot, window, "hand_added", "noticeFix")  # Save it
    wait_for(qtbot, lambda: window.replyLine.text() == "› Saved the new note.")
    wait_for(qtbot, lambda: "hand_added" not in window.notices.keys())
    assert committed_paths(repo) == [new]


def test_a_note_edited_again_after_its_notice_is_not_saved_by_the_click_and_the_notice_is_renewed(make_library, qtbot, library,
                                                                                                 box):
    from test_commit import head
    from test_delete import add_tag

    repo, rel = library
    add_tag(repo / rel, "first")
    window = make_library()
    _scan_into(box, repo)
    wait_for(qtbot, lambda: "hand_edited" in window.notices.keys())
    shown = window.notices._shown["hand_edited"][0]
    before = head(repo)
    add_tag(repo / rel, "second")  # after the notice was shown
    _click(qtbot, window, "hand_edited", "noticeFix")
    wait_for(qtbot, lambda: window.replyLine.text() == "› Not saved: the folder changed while the notice was showing. "
                            "Look at the notices again.")
    wait_for(qtbot, lambda: window.notices._shown["hand_edited"][0].hashes != shown.hashes)  # the next notice, as it is now
    assert head(repo) == before
    _click(qtbot, window, "hand_edited", "noticeFix")
    wait_for(qtbot, lambda: window.replyLine.text() == "› Saved your edit.")
    assert head(repo) != before


def test_save_the_new_name_commits_a_rename_and_the_video_is_not_put_on_the_deleted_list(make_library, qtbot, library, box):
    from test_commit import git

    repo, rel = library
    (repo / rel).rename(repo / "youtube" / "my-knot-notes.md")
    window = make_library()
    _scan_into(box, repo)
    wait_for(qtbot, lambda: "hand_renamed" in window.notices.keys() and "hand_deleted" not in window.notices.keys())
    assert label(notice_frame(window, "hand_renamed"), "noticeText").text() == (
        "How to tie a bowline knot was renamed to my-knot-notes.md. It's kept as it is.")
    _click(qtbot, window, "hand_renamed", "noticeFix")
    wait_for(qtbot, lambda: window.replyLine.text() == "› Saved the new name.")
    wait_for(qtbot, lambda: "hand_renamed" not in window.notices.keys())
    assert not find_in_list(repo) and git(repo, "ls-files", "--", "youtube/my-knot-notes.md").stdout.strip()


def test_bring_back_the_last_saved_copy_from_the_deleted_list_notice(make_library, qtbot, library, box):
    from test_commit import git

    repo, rel = library
    (repo / "deleted.json").write_text("[]\n", encoding="utf-8")
    git(repo, "add", "--", "deleted.json")
    git(repo, "commit", "-q", "--only", "-m", "a list", "--", "deleted.json")
    (repo / "deleted.json").write_text("{ not json", encoding="utf-8")
    window = make_library()
    box.set_deleted_list_problem("not valid JSON")
    wait_for(qtbot, lambda: "deleted_list" in window.notices.keys())
    _click(qtbot, window, "deleted_list", "noticeFix")
    wait_for(qtbot, lambda: window.replyLine.text() == "› Brought back the last saved copy of the deleted list.")
    wait_for(qtbot, lambda: "deleted_list" not in window.notices.keys())
    assert (repo / "deleted.json").read_text(encoding="utf-8") == "[]\n"


def test_a_hand_action_runs_off_the_window_thread_and_says_what_it_is_doing(make_library, qtbot, library, box, monkeypatch):
    import threading

    from transcript_shelf import commit

    repo, rel = library
    (repo / rel).unlink()
    threads = []
    real = commit.finish_hand_delete

    def recording(*args, **kwargs):
        threads.append(threading.current_thread())
        return real(*args, **kwargs)

    monkeypatch.setattr(commit, "finish_hand_delete", recording)
    window = make_library()
    _scan_into(box, repo)
    wait_for(qtbot, lambda: "hand_deleted" in window.notices.keys())
    with commit.git_lock():  # a slow push holds the library's one git lock
        _click(qtbot, window, "hand_deleted", "noticeFix")
        wait_for(qtbot, lambda: window.replyLine.text() == "› Finishing…")
        qtbot.wait(300)  # the window goes on answering
        window.addBox.setText("typing still works")
        assert window.addBox.text() == "typing still works" and not (repo / rel).exists()
        assert threads and all(thread is not threading.main_thread() for thread in threads)
        _click(qtbot, window, "hand_deleted", "noticeFix")  # a second press while it runs does nothing more
        qtbot.wait(100)
    wait_for(qtbot, lambda: window.replyLine.text() == "› Finished deleting: How to tie a bowline knot.")
    assert len(threads) == 1


def test_a_scan_that_fails_after_a_hand_action_does_not_say_nothing_was_changed(make_library, qtbot, library, box, monkeypatch):
    import sqlite3

    from transcript_shelf import commit

    repo, rel = library
    (repo / rel).unlink()
    window = make_library()
    _scan_into(box, repo)
    wait_for(qtbot, lambda: "hand_deleted" in window.notices.keys())
    real, calls = commit.hand_changes, []

    def second_look_fails(*args, **kwargs):
        calls.append(1)
        if len(calls) > 1:  # the look after the action (the action's own check is the first)
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(commit, "hand_changes", second_look_fails)
    _click(qtbot, window, "hand_deleted", "noticeFix")
    wait_for(qtbot, lambda: window.replyLine.text() == "› Finished deleting: How to tie a bowline knot.")
    assert len(calls) == 2 and not (repo / rel).exists() and find_in_list(repo)  # it was done, and the line says so
    assert box.take_push_request() is True  # and the commit is sent


def test_a_hand_action_that_is_refused_keeps_its_notice_and_says_why(make_library, qtbot, library, box):
    from test_commit import git

    repo, rel = library
    (repo / rel).unlink()
    window = make_library()
    _scan_into(box, repo)
    wait_for(qtbot, lambda: "hand_deleted" in window.notices.keys())
    git(repo, "checkout", "-q", "-b", "scratch")
    _click(qtbot, window, "hand_deleted", "noticeFix")
    wait_for(qtbot, lambda: window.replyLine.text().startswith("› Not finished: the library is in the middle of a merge"))
    qtbot.wait(100)
    assert "hand_deleted" in window.notices.keys() and not find_in_list(repo)  # nothing was changed; it can be tried again


def test_the_hand_notice_buttons_do_nothing_in_a_plain_folder(make, qtbot, box, repo):
    from transcript_shelf import notices as notice_words

    window = make(keep_as="folder")
    for action in ("hand_finish", "hand_bring_back", "hand_save", "restore_deleted_list"):
        window._notice_action(notice_words.hand_deleted_notice(((HAND_NOTE, "x"),)), action)
    assert window._jobs_out == [] and not window.replyRow.isVisible()  # a folder makes no git call: nothing even starts


# ---- deleting a note from a plain folder: to the Recycle Bin, never through git ---------------------------------------------

BIN_WORDS = ("Not deleted: the Recycle Bin on this drive is off or too small, and Transcript Shelf never deletes a note for "
             "good. Delete it yourself in File Explorer if you're sure.")


@pytest.fixture
def folder_note(tmp_path, store):
    """A plain folder (no git) with one note, filed today as the board knows it; the folder and the note's name."""
    from test_delete import file_it

    from transcript_shelf.line import FiledNote, folder_key

    folder = tmp_path / "plain"
    rel = file_it(folder, committed=False)
    store.add("https://www.youtube.com/watch?v=abc123", "")
    store.done(store.next().id, FiledNote(rel, "How to tie a bowline knot", "youtube", ("knots",), NOON - 60,
                                          folder_key(folder)))
    return folder, rel


@pytest.fixture
def make_folder(qtbot, store, box, clock, wall, opened, tmp_path, folder_note, monkeypatch):
    """A window on the plain folder, the question answered Delete, and the one real shell call replaced by one that takes the
    file away as the Recycle Bin would (the guard of conftest.py fails the test that does not)."""
    import os

    from transcript_shelf import read_screen, recycle

    asked, sent = [], []

    def ask(parent, prompt):
        asked.append(prompt)
        return True

    def shell(path, flags):
        sent.append((path, flags))
        os.unlink(path)
        return recycle.ShellOutcome(0, False, False, True)

    monkeypatch.setattr(read_screen, "ask_delete", ask)
    monkeypatch.setattr(recycle, "_shell_call", shell)
    monkeypatch.setattr(recycle, "_bin_will_take", lambda path: True)
    build = _builder(qtbot, store, box, clock, wall, opened, tmp_path, folder_note[0])

    def make():
        return build(keep_as="folder")

    make.asked, make.sent = asked, sent
    return make


def test_a_plain_folders_delete_goes_to_the_recycle_bin_and_offers_no_bring_back(make_folder, qtbot, folder_note, store, box):
    folder, rel = folder_note
    window = make_folder()
    page = _read_the_note(window, qtbot)
    assert page.findChild(QPushButton, "deleteNote").isVisibleTo(page)  # a folder has Delete… too
    page.findChild(QPushButton, "deleteNote").click()
    wait_for(qtbot, lambda: window._read_page is None)
    (prompt,) = make_folder.asked
    assert prompt.words == "It goes to the Recycle Bin. You can restore it from there." and prompt.site == "YouTube"
    assert prompt.title == "How to tie a bowline knot"
    assert not (folder / rel).exists() and [call[0] for call in make_folder.sent] == [str(folder / rel)]
    assert store.filed_today(NOON) == []
    wait_for(qtbot, lambda: len(rows(window)) == 0 and window.filedHeader.text() == "FILED TODAY 0")
    assert window.replyLine.text() == "› Deleted: How to tie a bowline knot. It's in the Recycle Bin."
    assert not window.bringButton.isVisible()  # Windows' Recycle Bin is the way back in a folder
    assert box.take_push_request() is False  # no backup of a folder to ask for
    assert not (folder / ".git").exists()  # and no git was started in it


def test_a_plain_folders_refused_delete_keeps_the_note_the_row_and_the_panel(make_folder, qtbot, folder_note, monkeypatch):
    from transcript_shelf import recycle

    folder, rel = folder_note
    monkeypatch.setattr(recycle, "_bin_will_take", lambda path: False)  # the drive's Recycle Bin is off
    window = make_folder()
    page = _read_the_note(window, qtbot)
    footer = page.findChild(QLabel, "readFooterText")
    page.findChild(QPushButton, "deleteNote").click()
    wait_for(qtbot, lambda: footer.text() == BIN_WORDS)
    assert window.replyLine.text() == "› " + BIN_WORDS
    assert window._read_page is page and (folder / rel).is_file() and make_folder.sent == [] and len(rows(window)) == 1


def _refusal(box, title="How to tie a bowline knot", video_id="abc123"):
    from transcript_shelf.progress import finished_reporter
    from transcript_shelf.worker import Outcome

    finished_reporter(box, today=lambda: date(2026, 12, 8))(
        Outcome("deleted", None, "You deleted this", title, "youtube", url="https://www.youtube.com/watch?v=" + video_id,
                topic="", deleted_on=date(2026, 12, 8), video_id=video_id))


def test_pasting_a_deleted_link_offers_bring_back_my_note_beside_file_it_anyway(make_library, qtbot, library, box):
    from transcript_shelf import commit

    repo, rel = library
    assert commit.delete_note(repo, rel, home=repo.parent / "home", today=lambda: date(2026, 12, 8)).ok
    window = make_library()
    _refusal(box)
    wait_for(qtbot, lambda: window.bringButton.isVisible())
    assert window.replyLine.text() == "› You deleted this on 8 Dec: How to tie a bowline knot (YouTube)."
    assert window.bringButton.text() == "Bring back my note" and window.replyButton.text() == "File it anyway"
    assert window.replyButton.isVisible()
    layout = window._reply_layout
    assert layout.indexOf(window.bringButton) < layout.indexOf(window.replyButton)  # Bring back my note comes first
    assert window.bringButton.property("tone") == "accent" and window.replyButton.property("tone") == "plain"
    qtbot.mouseClick(window.bringButton, Qt.MouseButton.LeftButton)
    wait_for(qtbot, lambda: window.replyLine.text() == "› Brought back: How to tie a bowline knot.")
    assert (repo / rel).is_file() and not find_in_list(repo) and window.readButton.isVisible()


def test_bring_back_my_note_says_when_the_history_has_no_copy_and_file_it_anyway_still_works(make_library, qtbot, box,
                                                                                               store):
    window = make_library()
    _refusal(box, title="Never saved", video_id="zzz999")
    wait_for(qtbot, lambda: window.bringButton.isVisible())
    qtbot.mouseClick(window.bringButton, Qt.MouseButton.LeftButton)
    wait_for(qtbot, lambda: window.replyLine.text().startswith("› No saved copy of this note was found"))
    assert window.replyLine.text() == ("› No saved copy of this note was found in the library's history. File it anyway "
                                       "transcribes it again.")
    # The reply offers what its words name, and only that (drawing 22): File it anyway as the one, main button; no Bring
    # back my note, which could only fail again; the words in the text colour, not as an error.
    assert window.replyButton.isVisible() and window.replyButton.text() == "File it anyway"
    assert window.replyButton.property("tone") == "accent" and not window.bringButton.isVisible()
    assert window.replyLine.property("kind") == "ok"
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    wait_for(qtbot, lambda: store.snapshot().waiting != [])
    assert store.snapshot().waiting[0].again == 1

