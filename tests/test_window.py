"""The main window: the add box and the replies, Now, Filed today, notices, and that only the main thread touches a
widget. Offscreen Qt; the window is built with its own clocks so no test waits on real time."""

import html
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QTextDocument
from PySide6.QtWidgets import (
    QAbstractButton, QFrame, QLabel, QLineEdit, QPushButton, QWidget,
)

from study_transcriber import theme, ui
from study_transcriber.progress import Filed, Progress, ProgressBox, Reply
from study_transcriber.window import MainWindow, StartNotice

LINK = "https://www.tiktok.com/@someone/video/7001"
OTHER_LINK = "https://www.youtube.com/watch?v=abc123"
# Markup and a network path in a title: it must be shown as these exact characters (written raw: two backslashes).
HOSTILE = r'<b>x</b><img src="\\host\share\p.png">'
NOON = time.mktime((2026, 11, 19, 12, 0, 0, 0, 0, -1))  # local time, so "today" is the same in every time zone


class Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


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
def make(qtbot, line, box, clock, wall, opened):
    def build(notices=(), blocked=False, open_outside=None):
        window = MainWindow(line, box, list(notices), blocked, open_outside or opened.append, clock=clock,
                            wall=wall, poll_ms=20)
        qtbot.addWidget(window)
        window.show()
        return window
    return build


def label(window, name) -> QLabel:
    found = window.findChild(QLabel, name)
    assert found is not None, name
    return found


def add(window, qtbot, text):
    window.addBox.setText(text)
    qtbot.keyClick(window.addBox, Qt.Key.Key_Return)


def wait_for(qtbot, condition):
    qtbot.waitUntil(condition, timeout=3000)


def filed(title="A title", site="TikTok", tags=("python", "data"), note="C:/notes/a.md", at=NOON):
    return Filed(title, site, tuple(tags), Path(note), at)


# ---- the frame of the window ------------------------------------------------------------------------------------

def test_window_frame_names_and_words(make):
    window = make()
    assert window.windowTitle() == "Transcriber"
    assert (window.width(), window.height()) == (1040, 760)
    assert (window.minimumWidth(), window.minimumHeight()) == (720, 520)
    assert window.addBox.accessibleName() == "Link or video file"
    # No drop instruction until Task 10 builds the file drop; the accessible name above stays.
    assert window.addBox.placeholderText() == "Paste a link, then tags"
    assert window.addButton.text() == "Add"
    assert isinstance(window.addBox, QLineEdit)
    for name in ("replyLine", "nowElapsed", "nowSite", "nowTitle", "nowDetail", "nowPercent", "filedHeader",
                 "filedEmpty", "chip0", "chip1", "chip2"):
        assert isinstance(window.findChild(QLabel, name), QLabel), name
    assert isinstance(window.replyButton, QPushButton)
    assert window.replyButton.text() == "Open note"
    for name in ("notices", "nowPanel", "nowChips", "nowBar", "filedList"):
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
    assert window.replyLine.text() == "› Paste a link first."
    assert window.addBox.text() == "   "  # the one reply that leaves the box alone


def test_already_filed_reply_has_open_note(make, qtbot, box, opened):
    window = make()
    note = Path("C:/notes/tiktok/2026-11-19-a.md")
    box.reply(Reply("plain", "Already filed: A title (TikTok)", note))
    wait_for(qtbot, lambda: window.replyButton.isVisible())
    assert window.replyLine.text() == "› Already filed: A title (TikTok)"
    assert window.replyButton.text() == "Open note"
    qtbot.mouseClick(window.replyButton, Qt.MouseButton.LeftButton)
    assert opened == [note]
    box.say("Added as number 3.")  # a reply with no note hides the button again
    wait_for(qtbot, lambda: not window.replyButton.isVisible())


@pytest.mark.parametrize("error", [OSError("no app"), ValueError("not allowed")])
def test_open_note_that_cannot_open_says_so(make, qtbot, box, error):
    def refuse(target):
        raise error
    window = make(open_outside=refuse)
    box.reply(Reply("ok", "Filed: A title (TikTok)", Path("C:/notes/a.md")))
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


def test_filed_row_shows_title_site_tags(make, qtbot, box, wall):
    window = make()
    wait_for(qtbot, lambda: window.filedHeader.text() == "FILED TODAY 0")
    assert window.filedEmpty.isVisible()
    assert window.filedEmpty.text() == "Nothing filed today."
    box.add_filed(filed("First", "TikTok", ("python", "data"), at=NOON - 300))
    box.add_filed(filed("Second", "YouTube", (), at=NOON - 7300))
    wait_for(qtbot, lambda: len(rows(window)) == 2)
    assert window.filedHeader.text() == "FILED TODAY 2"
    assert not window.filedEmpty.isVisible()
    # the box lists newest first, so the row order is the box's order
    assert [row_texts(r) for r in rows(window)] == [
        ["Second", "YouTube", "2h"], ["First", "TikTok · python, data", "5m"]]
    wall.now = NOON + 30  # the age moves on without any new filing
    box.add_filed(filed("Third", "X", ("a",), at=NOON + 20))
    wait_for(qtbot, lambda: len(rows(window)) == 3)
    assert row_texts(rows(window)[0]) == ["Third", "X · a", "now"]


def test_only_rows_filed_today_are_listed(make, qtbot, box):
    window = make()
    box.add_filed(filed("Yesterday", at=NOON - 86400))
    box.add_filed(filed("Today", at=NOON - 60))
    wait_for(qtbot, lambda: window.filedHeader.text() == "FILED TODAY 1")
    assert [row_texts(r)[0] for r in rows(window)] == ["Today"]


def test_a_very_long_reply_does_not_widen_the_window(make, qtbot, box):
    window = make()
    box.say("Already waiting as number 1: https://example.com/" + "a" * 2000)
    box.set(Progress("download", 1000.0, None))
    box.set_info("T" * 3000, "other")
    box.add_filed(filed("U" * 3000, tags=("v" * 500,)))
    wait_for(qtbot, lambda: window.replyLine.isVisible() and window.nowTitle.text() == "T" * 3000)
    wait_for(qtbot, lambda: len(rows(window)) == 1)
    assert window.centralWidget().minimumSizeHint().width() <= window.minimumWidth()
    assert window.replyLine.text().startswith("› Already waiting")


# ---- notices -----------------------------------------------------------------------------------------------------

def test_notices_show_under_the_reply_line(make):
    window = make(notices=[
        StartNotice("ERROR", "yt-dlp was not found."),
        StartNotice("WARN", "Deno is not installed."),
        StartNotice("INFO", "Recovered one link."),
    ], blocked=True)
    boxes = window.notices.findChildren(QFrame, "notice")
    assert [b.property("level") for b in boxes] == ["ERROR", "WARN", "INFO"]
    assert [label(b, "noticeTag").text() for b in boxes] == ["ERROR", "WARN", "INFO"]
    assert [label(b, "noticeText").text() for b in boxes] == [
        "yt-dlp was not found.", "Deno is not installed.", "Recovered one link."]
    notes = [b.findChild(QLabel, "noticeNote") for b in boxes]
    assert notes[0].text() == "Links you add or share are kept, and start once this is fixed."
    assert notes[1] is None and notes[2] is None  # only an ERROR carries the line
    assert window.notices.isVisible()
    assert not window.findChildren(QAbstractButton, "noticeButton")  # no buttons until Task 8


def test_no_notices_leaves_no_gap(make):
    window = make()
    assert not window.notices.isVisible()


# ---- outside text ------------------------------------------------------------------------------------------------

def test_outside_text_shown_as_plain_text(make, qtbot, box):
    window = make(notices=[StartNotice("ERROR", HOSTILE)])
    note = Path("C:/notes/a.md")
    box.set(Progress("download", 1000.0, None))
    box.set_info(HOSTILE, "tiktok")
    box.add_filed(filed(HOSTILE, "TikTok", (HOSTILE,), str(note)))
    box.reply(Reply("plain", f"Already filed: {HOSTILE} (TikTok)", note))
    wait_for(qtbot, lambda: window.nowTitle.text() == HOSTILE and len(rows(window)) == 1)
    wait_for(qtbot, lambda: window.replyLine.isVisible())
    assert window.nowTitle.text() == HOSTILE
    assert window.replyLine.text() == f"› Already filed: {HOSTILE} (TikTok)"
    assert row_texts(rows(window)[0])[0] == HOSTILE
    assert row_texts(rows(window)[0])[1] == f"TikTok · {HOSTILE}"
    assert label(window.notices, "noticeText").text() == HOSTILE
    labels = window.findChildren(QLabel)
    assert len(labels) >= 18  # a real count (it is 18 today): the loop below must have labels to look at
    for each in labels:
        assert each.textFormat() == Qt.TextFormat.PlainText, (each.objectName(), each.text())
    # The tooltips show the same characters: as a rich-text tooltip they read back as the text itself.
    tipped = [w for w in window.findChildren(QWidget) if w.toolTip()]
    assert len(tipped) >= 4  # now title, reply line, filed title and meta at least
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
    button = QPushButton()
    for widget in (label_, field, button):
        qtbot.addWidget(widget)
        ui.plain(widget, HOSTILE)
        assert widget.text() == HOSTILE
    assert label_.textFormat() == Qt.TextFormat.PlainText


# ---- the worker never touches a widget -------------------------------------------------------------------------

def test_worker_never_touches_widgets(make, qtbot, box, line, monkeypatch):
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
            box.add_filed(filed("A title", "TikTok", ("python",), at=NOON))
            box.reply(Reply("ok", "Filed: A title (TikTok)", Path("C:/notes/a.md")))
            line.done(item.id)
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


# ---- Now, on the written-post route ------------------------------------------------------------------------------

POST_DETAIL = "Text as given by X's embed; may be cut short."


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
