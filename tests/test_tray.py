"""Task 9: the tray, the notifications, the close question and carrying on.

The pure parts (the tray's state and status line, when a notification is due and its words) are tested without Qt;
the window's close question and its tray are tested offscreen with the tray's pop-up and the question's box replaced
(nothing is shown for real: no Windows notification, no real tray); the worker's end is tested with a thread."""

import os
import threading
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from transcript_shelf import mark, theme, tray, worker
from transcript_shelf.commit import BackupState
from transcript_shelf.download import StepFailed
from transcript_shelf.line import FiledNote, MemoryLine
from transcript_shelf.linestore import LineStore
from transcript_shelf.progress import Progress, ProgressBox
from transcript_shelf.settings import Settings
from transcript_shelf.tray import (
    CloseQuestion, Emptied, InTray, NewNeed, Notifier, PhoneRefused, StillWorking, Stuck, TrayIcon, Watcher,
    icon_pixmap, status_line, tray_state,
)
from transcript_shelf.window import MainWindow

LINK = "https://www.tiktok.com/@someone/video/7001"
OTHER = "https://www.youtube.com/watch?v=abc123"
THIRD = "https://www.facebook.com/watch/?v=33"
IDLE_WORDS = "Idle. Nothing waiting."
STILL_WORKING_BODY ="Transcript Shelf keeps going in the tray and tells you when all is done."
IN_TRAY_BODY = ("It keeps checking your phone inbox and filing links. To quit, right-click its icon here and choose "
                "Quit.")
STALL = "No new text for 10 minutes, so the run was stopped. The audio is kept."
SHOTS = os.environ.get("TRANSCRIPT_SHELF_SHOTS")  # set by the builder to take the screenshots; unset in the suite


def item(id, url=LINK, title="", message="", step="", interrupted=0, attempts=1):
    return SimpleNamespace(id=id, url=url, title=title, platform="", message=message, step=step, topic="",
                           interrupted=interrupted, audio=None, source="paste", file_path=None, file_id=None, again=0,
                           attempts=attempts)


def snap(done=0, current=None, waiting=(), failed=()):
    return SimpleNamespace(done=done, current=current, waiting=list(waiting), failed=list(failed))


@pytest.fixture(autouse=True)
def look(qapp):
    theme.apply(qapp, "dark")
    yield
    QApplication.setQuitOnLastWindowClosed(True)  # a test that hid a window left it off


# ---- the tray's state and its status line -------------------------------------------------------------------------

def test_tray_state_idle_working_needs():
    assert tray_state(snap()) == "idle"
    assert tray_state(snap(current=item(1))) == "working"
    assert tray_state(snap(waiting=[item(1)])) == "working"
    assert tray_state(snap(failed=[item(1)])) == "needs"
    assert tray_state(snap(current=item(1), failed=[item(2)])) == "needs"  # needs wins over working
    assert tray_state(snap(waiting=[item(1)], failed=[item(2)])) == "needs"


def test_tray_state_with_the_worker_held_back_does_not_say_working():
    assert tray_state(snap(waiting=[item(1)]), blocked=True) == "idle"  # nothing runs: the worker is not started
    assert tray_state(snap(waiting=[item(1)], failed=[item(2)]), blocked=True) == "needs"


def test_status_line_words():
    running = Progress("transcribe", 0.0, 886, at=563.0, of=886.0)
    two_waiting = [item(2), item(3)]
    assert status_line(snap(), None, False) == "Idle. Nothing waiting."
    assert status_line(snap(current=item(1), waiting=two_waiting), running, False) == (
        "Transcribing 9:23 of 14:46 · 2 waiting")
    assert status_line(snap(current=item(1)), running, False) == "Transcribing 9:23 of 14:46"  # no " · 0 waiting"
    assert status_line(snap(failed=[item(1)]), None, False) == "1 needs you · nothing running"
    assert status_line(snap(failed=[item(1), item(2)]), None, False) == "2 need you · nothing running"
    assert status_line(snap(current=item(1), failed=[item(2)]), running, False) == (
        "1 needs you · Transcribing 9:23 of 14:46")
    assert status_line(snap(waiting=two_waiting), None, True) == "Waiting for the problem to be fixed · 2 waiting"
    assert status_line(snap(), None, True) == "Idle. Nothing waiting."  # held back with nothing waiting


def test_step_words_follow_the_step_on_show():
    assert tray.step_words(None) == "Starting"
    assert tray.step_words(Progress("download", 0.0, None)) == "Downloading"
    assert tray.step_words(Progress("transcribe", 0.0, 60)) == "Transcribing"  # no line from the engine yet
    assert tray.step_words(Progress("transcribe", 0.0, 886, at=563.0, of=886.0)) == "Transcribing 9:23 of 14:46"
    assert tray.step_words(Progress("transcribe", 0.0, 886, at=5.0)) == "Transcribing 0:05 of 14:46"  # length from the site
    assert tray.step_words(Progress("check", 0.0, None)) == "Filing"
    assert tray.step_words(Progress("write", 0.0, None)) == "Filing"
    assert tray.step_words(Progress("details", 0.0, None, route="post")) == "Getting the post"
    assert tray.step_words(Progress("check", 0.0, None, route="post")) == "Filing"


# ---- when a notification is due, and its words --------------------------------------------------------------------

def test_notification_words():
    n = Notifier()
    assert n.words(Emptied(4, 0, "", True)) == ("All done", "4 filed. Backup up to date.", "board")
    assert n.words(Emptied(4, 0, "", False)) == ("All done", "4 filed.", "board")
    assert n.words(Emptied(6, 1, "Why I left", False)) == ("All done", "6 filed. 1 needs you: Why I left.", "needs")
    assert n.words(Emptied(6, 1, "www.facebook.com/watch", True))[1] == "6 filed. 1 needs you: www.facebook.com/watch."
    assert n.words(Emptied(6, 1, "https://example.com/v/1?t=SECRET", True))[1] == (
        "6 filed. 1 needs you: a link on example.com.")  # never a raw link, even if one is handed over
    assert n.words(Emptied(6, 3, "x", True)) == ("All done", "6 filed. 3 need you.", "needs")
    assert n.words(Emptied(0, 1, "A clip", True)) == ("All done", "1 needs you: A clip.", "needs")  # no "0 filed."
    assert n.words(Emptied(0, 2, "A clip", True)) == ("All done", "2 need you.", "needs")
    assert n.words(Emptied(0, 0, "", True)) == ("All done", "Nothing new was filed.", "board")
    assert n.words(NewNeed("A clip", "The download could not start.")) == (
        "A link needs you", "A clip: The download could not start.", "needs")
    assert n.words(Stuck()) == (
        "A link needs you",
        "Transcribe stopped: no new text for 10 minutes. The audio is kept; retry when you like.", "needs")
    assert n.words(StillWorking()) == ("Still working", STILL_WORKING_BODY, "board")
    assert n.words(InTray()) == ("Still running in the tray", IN_TRAY_BODY, "board")
    assert n.should_notify(InTray(), False) and not n.should_notify(InTray(), True)


def test_a_long_title_and_reason_are_cut_for_the_notification():
    n = Notifier()
    title, body, _ = n.words(NewNeed("T" * 300, "R" * 500))
    assert len(body) < 260 and body.startswith("T" * 20) and "…" in body  # Windows keeps about 255 characters
    assert len(n.words(Emptied(1, 1, "T" * 300, False))[1]) < 260


def test_no_notify_when_window_active():
    n = Notifier()
    events = [Emptied(1, 0, "", True), NewNeed("a", "b"), Stuck(), StillWorking(), PhoneRefused()]
    assert [n.should_notify(e, window_active=True) for e in events] == [False] * 5
    assert [n.should_notify(e, window_active=False) for e in events] == [True] * 5
    assert n.should_notify(object(), window_active=False) is False  # only the five named events are ever told


def test_the_phone_key_refused_has_its_words_and_opens_needs_you():
    assert Notifier().words(PhoneRefused()) == (
        "Phone inbox", "The laptop key was refused, so shares are not being collected. They are safe on GitHub.", "needs")


def watcher(counts=None):
    asked = []

    def filed_since(at):
        asked.append(at)
        return (counts or {"n": 0})["n"]
    return Watcher(filed_since), asked


def test_notify_on_empty_and_on_new_need_only():
    counts = {"n": 0}
    w, asked = watcher(counts)
    a, b = item(1, title="First"), item(2, title="Second")
    assert w.update(snap(), False, "unknown", 0.0, 100.0) == []
    assert w.update(snap(current=a, waiting=[b]), False, "unknown", 1.0, 101.0) == []
    counts["n"] = 1  # the first filed: nothing is said for a filed link
    assert w.update(snap(done=1, current=b), False, "after_line", 2.0, 102.0) == []
    counts["n"] = 2
    assert w.update(snap(done=2), False, "after_line", 3.0, 103.0) == []  # empty now, but the backup is still to go out
    assert w.update(snap(done=2), False, "pushing", 3.6, 103.6) == []
    events = w.update(snap(done=2), False, "up_to_date", 4.5, 104.5)
    assert events == [Emptied(2, 0, "", True)]
    assert asked == [100.0]  # filed counted since the line was last seen idle: the whole run
    assert w.update(snap(done=2), False, "up_to_date", 5.5, 105.5) == []  # said once


def test_a_failure_while_links_wait_is_one_notification_and_the_empty_one_names_it():
    counts = {"n": 0}
    w, _ = watcher(counts)
    a, b = item(1, title="First", message="The download could not start."), item(2, title="Second")
    assert w.update(snap(), False, "unknown", 0.0, 100.0) == []
    assert w.update(snap(current=a, waiting=[b]), False, "unknown", 1.0, 101.0) == []
    failed = w.update(snap(current=b, failed=[a]), False, "unknown", 2.0, 102.0)
    assert failed == [NewNeed("First", "The download could not start.")]
    assert w.update(snap(current=b, failed=[a]), False, "unknown", 2.5, 102.5) == []  # not again on the next look
    counts["n"] = 1
    assert w.update(snap(done=1, failed=[a]), False, "up_to_date", 3.0, 103.0) == []
    assert w.update(snap(done=1, failed=[a]), False, "up_to_date", 4.2, 104.2) == [Emptied(1, 1, "First", True)]


def test_the_last_links_failure_is_told_once_by_the_empty_notification():
    w, _ = watcher()
    a = item(1, title="Only", message="The download could not start.")
    assert w.update(snap(), False, "up_to_date", 0.0, 100.0) == []
    assert w.update(snap(current=a), False, "up_to_date", 1.0, 101.0) == []
    assert w.update(snap(failed=[a]), False, "up_to_date", 2.0, 102.0) == []  # no "A link needs you" as well
    assert w.update(snap(failed=[a]), False, "up_to_date", 3.2, 103.2) == [Emptied(0, 1, "Only", True)]


def test_a_stalled_run_is_told_as_stuck_and_an_unstoppable_one_by_the_stuck_signal():
    w, _ = watcher()
    stalled = item(1, title="Slow", message=STALL)
    from transcript_shelf import captions
    unstoppable = item(2, title="Hung", message=captions.UNSTOPPABLE_MESSAGE + " Kept.")
    waiting = item(3)
    w.update(snap(), False, "unknown", 0.0, 100.0)
    w.update(snap(current=stalled, waiting=[waiting]), False, "unknown", 1.0, 101.0)
    assert w.update(snap(current=waiting, failed=[stalled]), False, "unknown", 2.0, 102.0) == [Stuck()]
    out = w.update(snap(current=waiting, failed=[stalled, unstoppable]), False, "unknown", 3.0, 103.0, stuck=True)
    assert out == [Stuck(unstoppable=True)]  # the signal the window took from the box, with the failed attempt


def test_the_stuck_signal_makes_a_failure_stuck_whatever_its_message_says():
    w, _ = watcher()
    odd = item(1, title="Odd", message="Something the signal knows better.")
    w.update(snap(), False, "unknown", 0.0, 100.0)
    w.update(snap(current=odd, waiting=[item(2)]), False, "unknown", 1.0, 101.0)
    assert w.update(snap(current=item(2), failed=[odd]), False, "unknown", 2.0, 102.0, stuck=True) == [
        Stuck(unstoppable=True)]


def test_the_last_links_stuck_run_is_one_notification_with_its_instructions():
    from transcript_shelf import captions
    for message, kind in ((STALL, "stall"), (captions.UNSTOPPABLE_MESSAGE + " Kept.", "unstoppable")):
        w, _ = watcher({"n": 2})
        entry = item(1, title="Last", message=message)
        w.update(snap(), False, "up_to_date", 0.0, 100.0)
        w.update(snap(current=entry), False, "up_to_date", 1.0, 101.0)
        assert w.update(snap(done=2, failed=[entry]), False, "up_to_date", 2.0, 102.0,
                        stuck=kind == "unstoppable") == []
        [event] = w.update(snap(done=2, failed=[entry]), False, "up_to_date", 3.2, 103.2)
        assert event == Emptied(2, 1, "Last", True, kind)
        title, body, target = Notifier().words(event)
        assert (title, target) == ("All done", "needs")
        assert body.startswith("2 filed. 1 needs you: Last. ") and (
            "no new text for 10 minutes" if kind == "stall" else "could not be stopped") in body


def test_a_backup_that_never_settles_does_not_hold_the_empty_notification_for_ever():
    w, _ = watcher()
    w.update(snap(), False, "unknown", 0.0, 100.0)
    w.update(snap(current=item(1)), False, "unknown", 1.0, 101.0)
    assert w.update(snap(done=1), False, "pushing", 2.0, 102.0) == []
    assert w.update(snap(done=1), False, "pushing", 20.0, 120.0) == []
    assert w.update(snap(done=1), False, "pushing", 33.0, 133.0) == [Emptied(0, 0, "", False)]


def test_a_link_that_ran_and_ended_between_two_looks_still_counts():
    counts = {"n": 1}
    w, _ = watcher(counts)
    w.update(snap(), False, "unknown", 0.0, 100.0)
    assert w.update(snap(done=1), False, "up_to_date", 1.0, 101.0) == []  # seen empty, a link was done meanwhile
    assert w.update(snap(done=1), False, "up_to_date", 2.2, 102.2) == [Emptied(1, 0, "", True)]


def test_removing_the_last_waiting_link_before_it_runs_is_not_all_done():
    w, asked = watcher()
    assert w.update(snap(), False, "up_to_date", 0.0, 100.0) == []
    assert w.update(snap(waiting=[item(1)]), False, "up_to_date", 1.0, 101.0) == []  # waits, never runs
    for t in range(2, 8):
        assert w.update(snap(), False, "up_to_date", float(t), 100.0 + t) == []  # taken out again: no link ran
    assert asked == []


def test_work_arriving_while_an_empty_line_waits_for_its_backup_keeps_that_notification():
    counts = {"n": 1}
    w, _ = watcher(counts)
    first = item(1, title="First")
    w.update(snap(), False, "unknown", 0.0, 100.0)
    w.update(snap(current=first), False, "unknown", 1.0, 101.0)
    assert w.update(snap(done=1), False, "after_line", 2.0, 102.0) == []  # empty, the backup still to go out
    # more work arrives before the backup settled: the first empty line is still told, once, with what it had
    out = w.update(snap(done=1, current=item(2)), False, "after_line", 2.4, 102.4)
    assert out == [Emptied(1, 0, "", False)]
    counts["n"] = 2
    assert w.update(snap(done=2), False, "after_line", 3.0, 103.0) == []
    assert w.update(snap(done=2), False, "up_to_date", 4.5, 104.5) == [Emptied(2, 0, "", True)]


def test_work_arriving_during_the_first_moment_of_an_empty_line_does_not_lose_it():
    w, _ = watcher({"n": 1})
    w.update(snap(), False, "unknown", 0.0, 100.0)
    w.update(snap(current=item(1)), False, "unknown", 1.0, 101.0)
    assert w.update(snap(done=1), False, "up_to_date", 2.0, 102.0) == []
    assert w.update(snap(done=1, waiting=[item(2)]), False, "up_to_date", 2.3, 102.3) == [Emptied(1, 0, "", True)]


def test_a_failure_retried_and_failed_again_between_two_looks_is_told_again():
    w, _ = watcher()
    first = item(1, title="Again", message="The download could not start.", attempts=1)
    again = item(1, title="Again", message="The download could not start.", attempts=2)  # same row, a new attempt
    other = item(2, title="Other")
    w.update(snap(failed=[first]), False, "up_to_date", 0.0, 100.0)  # failed before the window opened
    w.update(snap(current=other, waiting=[item(3)], failed=[first]), False, "up_to_date", 1.0, 101.0)
    # retried and failed again inside one poll: same id, one more attempt, while other links still wait
    assert w.update(snap(current=other, waiting=[item(3)], failed=[again]), False, "up_to_date", 1.3, 101.3) == [
        NewNeed("Again", "The download could not start.")]
    assert w.update(snap(current=other, waiting=[item(3)], failed=[again]), False, "up_to_date", 1.6, 101.6) == []


def test_a_retry_that_was_the_only_work_still_gets_its_summary():
    w, _ = watcher()
    first = item(1, title="Again", message="No.", attempts=1)
    again = item(1, title="Again", message="No.", attempts=2)
    w.update(snap(failed=[first]), False, "up_to_date", 0.0, 100.0)
    assert w.update(snap(failed=[again]), False, "up_to_date", 1.0, 101.0) == []  # failed again between two looks
    assert w.update(snap(failed=[again]), False, "up_to_date", 2.2, 102.2) == [Emptied(0, 1, "Again", True)]


def test_a_notification_never_shows_a_raw_link():
    signed = "https://user:pw@www.youtube.com/watch?v=abc&X-Amz-Signature=TOKEN123#frag456"
    elsewhere = "https://files.example.com:8443/private/a.mp4?token=SECRET789&sig=zz#part"
    for url, named in ((signed, "a YouTube link"), (elsewhere, "a link on files.example.com"),
                       ("https://www.instagram.com/reel/AbC/?igsh=SECRET789", "an Instagram link"),
                       ("https://x.com/a/status/1?s=SECRET789", "an X link")):
        w, _ = watcher({"n": 0})
        bad = item(1, url=url, title="", message="The download could not start.")
        w.update(snap(), False, "up_to_date", 0.0, 100.0)
        w.update(snap(current=item(2), waiting=[item(3)]), False, "up_to_date", 1.0, 101.0)
        [event] = w.update(snap(current=item(3), failed=[bad]), False, "up_to_date", 2.0, 102.0)
        assert event == NewNeed(named, "The download could not start.")
        body = Notifier().words(event)[1]
        for secret in ("TOKEN123", "frag456", "SECRET789", "pw", "user", "/private", "/watch", "8443", "a.mp4", "?"):
            assert secret not in body, (secret, body)
        w.update(snap(done=1, failed=[bad]), False, "up_to_date", 3.0, 103.0)
        [event] = w.update(snap(done=1, failed=[bad]), False, "up_to_date", 4.2, 104.2)
        assert event.first_failure == named
        assert "TOKEN123" not in Notifier().words(event)[1] and "SECRET789" not in Notifier().words(event)[1]


def test_a_title_is_still_what_a_notification_names():
    w, _ = watcher()
    w.update(snap(), False, "up_to_date", 0.0, 100.0)
    w.update(snap(current=item(2), waiting=[item(3)]), False, "up_to_date", 1.0, 101.0)
    bad = item(1, url="https://a.example/x?t=SECRET", title="Why I left", message="No.")
    assert w.update(snap(current=item(3), failed=[bad]), False, "up_to_date", 2.0, 102.0) == [NewNeed("Why I left", "No.")]


def test_nothing_is_told_for_an_idle_line_or_what_was_there_at_the_start():
    w, _ = watcher()
    old = item(1, title="Old", message="x")
    for t in range(5):
        assert w.update(snap(failed=[old]), False, "up_to_date", float(t), 100.0 + t) == []
    assert w.update(snap(waiting=[item(2)]), True, "up_to_date", 6.0, 106.0) == []  # held back: nothing runs


def test_a_run_that_was_going_at_the_start_is_told_when_it_ends():
    w, _ = watcher()
    assert w.update(snap(current=item(1)), False, "unknown", 0.0, 100.0) == []
    assert w.update(snap(done=1), False, "up_to_date", 1.0, 101.0) == []
    assert w.update(snap(done=1), False, "up_to_date", 2.2, 102.2) == [Emptied(0, 0, "", True)]


# ---- the icon ----------------------------------------------------------------------------------------------------

def _count(image, colour: str, tolerance=6) -> int:
    want = QColor(colour)
    found = 0
    for x in range(image.width()):
        for y in range(image.height()):
            pixel = image.pixelColor(x, y)
            if pixel.alpha() > 200 and all(abs(a - b) <= tolerance for a, b in (
                    (pixel.red(), want.red()), (pixel.green(), want.green()), (pixel.blue(), want.blue()))):
                found += 1
    return found


# The tray's drawings, its state dot and high contrast are tested in test_mark.py, beside the rest of the mark.


@pytest.mark.parametrize("stored, light", [(1, True), (0, False)])
def test_the_taskbar_shade_is_windows_own_not_the_apps_theme(qapp, monkeypatch, stored, light):
    """The app sets Qt's colour scheme to its own theme (so title bars match the window), so the tray reads the
    taskbar's own setting, Windows' system theme, whatever the app's theme is."""
    asked = []

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def open_key(root, path):
        asked.append(path)
        return Key()

    monkeypatch.setattr(tray.winreg, "OpenKey", open_key)
    monkeypatch.setattr(tray.winreg, "QueryValueEx", lambda key, name: (stored, 4) if name == "SystemUsesLightTheme" else None)
    try:
        theme.apply(qapp, "dark" if light else "light")  # the app's theme says the opposite
        assert tray._taskbar_is_light() is light
        assert asked == [r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"]
    finally:
        qapp.styleHints().unsetColorScheme()
        theme.apply(qapp, "dark")
        qapp.styleHints().unsetColorScheme()


def test_the_taskbar_shade_falls_back_to_qt_when_windows_cannot_say(qapp, monkeypatch):
    def refuse(root, path):
        raise OSError("no such key")

    monkeypatch.setattr(tray.winreg, "OpenKey", refuse)
    monkeypatch.setattr(type(qapp.styleHints()), "colorScheme", lambda self: Qt.ColorScheme.Light)
    assert tray._taskbar_is_light() is True


def test_icon_dot_grows_with_the_icon_and_doubles_with_it():
    """The tray's own drawings and the dot's placing are in test_mark.py."""
    assert mark.dot_box(16)[2] < mark.dot_box(20)[2] < mark.dot_box(24)[2] < mark.dot_box(32)[2]
    assert all(mark.dot_box(2 * size) == tuple(2 * v for v in mark.dot_box(size)) for size in (16, 20, 24))


def test_tray_icon_menu_tooltip_and_clicks(qtbot):
    icon = TrayIcon()
    assert icon.state == "idle" and icon.toolTip() == "Transcript Shelf: Idle. Nothing waiting."
    texts = [a.text() for a in icon.contextMenu().actions()]
    assert texts == ["Idle. Nothing waiting.", "Open Transcript Shelf", "Quit"]
    assert icon.statusAction.isEnabled() is False  # the status line is not clickable
    before = icon.icon().cacheKey()
    icon.set_state("working", "Transcribing 9:23 of 14:46 · 2 waiting")
    assert icon.state == "working" and icon.toolTip() == "Transcript Shelf: Transcribing 9:23 of 14:46 · 2 waiting"
    assert icon.statusAction.text() == "Transcribing 9:23 of 14:46 · 2 waiting"
    assert icon.icon().cacheKey() != before
    icon.set_state("needs", "1 needs you · nothing running")
    assert icon.icon().cacheKey() != before

    opened, quit_asked, clicked = [], [], []
    icon.openRequested.connect(lambda: opened.append(1))
    icon.quitRequested.connect(lambda: quit_asked.append(1))
    icon.notificationClicked.connect(clicked.append)
    for reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
        icon.activated.emit(reason)
    for reason in (QSystemTrayIcon.ActivationReason.Context, QSystemTrayIcon.ActivationReason.MiddleClick):
        icon.activated.emit(reason)  # the menu opens by itself on Context; a middle click does nothing
    assert opened == [1, 1]
    icon.openAction.trigger()
    icon.quitAction.trigger()
    assert opened == [1, 1, 1] and quit_asked == [1]
    shown = []
    icon._show = lambda title, body: shown.append((title, body))
    icon.popup("All done", "1 filed.", "board")
    icon.messageClicked.emit()
    icon.popup("A link needs you", "x: y", "needs")
    icon.messageClicked.emit()
    assert shown == [("All done", "1 filed."), ("A link needs you", "x: y")]
    assert clicked == ["board", "needs"]


# ---- the close question's box -----------------------------------------------------------------------------------

def test_close_question_words_and_buttons(qtbot):
    box = CloseQuestion(1, 2)
    qtbot.addWidget(box)
    assert box.windowTitle() == "Transcript Shelf" and box.isModal()
    assert box.titleLabel.text() == "Still working: 1 running, 2 waiting"
    assert box.bodyLabel.text() == ("Keep going in the tray and you'll get a notification when all is done. Or quit "
                                    "now: the line is kept, and it carries on next time you open it.")
    assert [b.text() for b in (box.keepButton, box.quitButton, box.cancelButton)] == [
        "Keep working in the tray", "Quit now", "Cancel"]
    assert box.keepButton.isDefault() and not box.quitButton.isDefault() and not box.cancelButton.isDefault()
    assert CloseQuestion(0, 3).titleLabel.text() == "Still working: 3 waiting"
    assert CloseQuestion(1, 0).titleLabel.text() == "Still working: 1 running"
    assert tray.close_title(1, 0) == "Still working: 1 running"


@pytest.mark.parametrize("how, choice", [("keep", "keep"), ("quit", "quit"), ("cancel", "cancel"),
                                         ("escape", "cancel"), ("enter", "keep"), ("closed", "cancel")])
def test_close_question_answers(qtbot, how, choice):
    box = CloseQuestion(1, 0)
    qtbot.addWidget(box)
    box.show()
    if how in ("keep", "quit", "cancel"):
        getattr(box, f"{how}Button").click()
    elif how == "escape":
        qtbot.keyClick(box, Qt.Key.Key_Escape)
    elif how == "enter":
        qtbot.keyClick(box, Qt.Key.Key_Return)
    else:
        box.close()  # the title bar's close
    assert box.choice == choice and not box.isVisible()


# ---- the window with a tray -----------------------------------------------------------------------------------

class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def settings_closing_to(tmp_path, close_to: str) -> Settings:
    return Settings(transcripts=tmp_path / "transcripts", transcripts_remote="", engine=tmp_path / "engine",
                    ytdlp=tmp_path / "yt-dlp.exe", word_list="", home=tmp_path / "home", close_to=close_to)


class Rig:
    """A window with a tray attached, the close question and the pop-up replaced by recorders. ``close_to`` is the
    setting in force: "quit" (the Task 9 behaviour most tests here are of: an idle close quits, a busy one asks),
    "tray" (closing keeps the app running in the tray), or None (no settings could be read)."""

    def __init__(self, qtbot, tmp_path, line, blocked=False, close_to: str | None = "quit"):
        self.line = line
        self.box = ProgressBox()
        self.clock = Clock(1000.0)
        self.wall = Clock(time.mktime((2026, 11, 19, 12, 0, 0, 0, 0, -1)))
        settings = None if close_to is None else settings_closing_to(tmp_path, close_to)
        self.window = MainWindow(line, self.box, [], blocked, [].append, tmp_path / "home", tmp_path / "transcripts",
                                 clock=self.clock, wall=self.wall, poll_ms=20, settings_now=lambda: settings)
        qtbot.addWidget(self.window)
        self.window.show()
        self.asked: list[tuple[int, int]] = []
        self.answer = "cancel"
        self.window._ask_close = self._ask
        self.popups: list[tuple[str, str]] = []
        self.tray = TrayIcon()
        self.tray._show = lambda title, body: self.popups.append((title, body))
        self.quitting = threading.Event()
        self.quits: list[int] = []
        self.window.attach_tray(self.tray, Notifier(), self.quitting, lambda: self.quits.append(1))
        self.window._window_active = lambda: False  # the window is behind something else, unless a test says not

    def _ask(self, running, waiting):
        self.asked.append((running, waiting))
        return self.answer


@pytest.fixture
def rig(qtbot, tmp_path):
    line = MemoryLine()
    return Rig(qtbot, tmp_path, line)


@pytest.fixture
def store_rig(qtbot, tmp_path):
    store = LineStore(tmp_path / "line.db")
    yield Rig(qtbot, tmp_path, store)
    store.close()


def run_one(line, url=LINK):
    line.add(url, "")
    return line.next()


def test_close_idle_quits(rig):
    rig.window.close()
    assert rig.asked == []  # nothing runs or waits: no question
    assert rig.quits == [1] and rig.quitting.is_set()
    assert rig.line.meta_get("closed_cleanly") == "1"
    assert not rig.window.isVisible()


def test_close_with_only_failed_links_or_a_held_back_worker_quits_at_once(qtbot, tmp_path):
    line = MemoryLine()
    line.add(LINK, "")
    failing = line.next()
    line.fail(failing.id, "download", "x")
    first = Rig(qtbot, tmp_path, line)
    first.window.close()
    assert first.asked == [] and first.quits == [1]  # failed rows are allowed
    held = MemoryLine()
    held.add(OTHER, "")
    second = Rig(qtbot, tmp_path, held, blocked=True)
    second.window.close()
    assert second.asked == [] and second.quits == [1]  # a waiting link the worker will not take is not work


@pytest.mark.parametrize("running, waiting", [(1, 0), (1, 2), (0, 2)])
def test_close_busy_asks_three_ways(qtbot, tmp_path, monkeypatch, running, waiting):
    line = MemoryLine()
    if running:
        run_one(line)
    for number in range(waiting):
        line.add(f"https://example.com/{number}", "")
    rig = Rig(qtbot, tmp_path, line)
    rig.window.close()
    assert rig.asked == [(running, waiting)] and rig.quits == []  # cancel: the window stays, nothing ended
    assert rig.window.isVisible() and not rig.quitting.is_set()
    assert rig.line.meta_get("closed_cleanly") != "1"
    # and the real box is the one with the three answers
    del rig.window._ask_close  # the real question from here on
    seen = []

    def fake_exec(self):
        seen.append((self.titleLabel.text(), [b.text() for b in (self.keepButton, self.quitButton, self.cancelButton)]))
        self.cancelButton.click()
        return 0
    monkeypatch.setattr(CloseQuestion, "exec", fake_exec)
    rig.window.close()
    assert seen == [(tray.close_title(running, waiting), ["Keep working in the tray", "Quit now", "Cancel"])]
    assert rig.window.isVisible() and rig.quits == []


def test_a_second_close_while_the_question_is_up_is_not_asked_again(rig, monkeypatch):
    run_one(rig.line)
    del rig.window._ask_close
    seen = []

    def fake_exec(self):
        seen.append(self.parent())
        rig.tray.quitAction.trigger()  # the tray's Quit pressed while the question is on screen
        self.cancelButton.click()
        return 0
    monkeypatch.setattr(CloseQuestion, "exec", fake_exec)
    rig.window.close()
    assert len(seen) == 1 and rig.quits == [] and rig.window.isVisible()


def test_the_question_is_asked_with_the_window_hidden_too(rig, monkeypatch):
    run_one(rig.line)
    del rig.window._ask_close
    rig.window.hide()
    seen = []

    def fake_exec(self):
        seen.append(self.parent())
        self.quitButton.click()
        return 0
    monkeypatch.setattr(CloseQuestion, "exec", fake_exec)
    rig.tray.quitAction.trigger()
    assert seen == [None] and rig.quits == [1] and rig.line.snapshot().current is None


def test_cancel_leaves_the_window_working(rig):
    run_one(rig.line)
    rig.answer = "cancel"
    rig.window.close()
    assert rig.window.isVisible() and rig.window._timer.isActive()
    assert rig.popups == [] and rig.quits == [] and not rig.quitting.is_set()


def test_keep_working_hides_and_notifies(rig):
    run_one(rig.line)
    rig.answer = "keep"
    rig.window.close()
    assert not rig.window.isVisible()  # hidden, not closed
    assert rig.popups == [("Still working", STILL_WORKING_BODY)]  # once
    assert QApplication.quitOnLastWindowClosed() is False  # the tray keeps the app alive while hidden
    assert rig.quits == [] and not rig.quitting.is_set()
    assert rig.window._timer.isActive()  # still watching the line: the tray icon and "All done" depend on it
    assert rig.line.meta_get("closed_cleanly") != "1"
    rig.window.bring_to_front()  # the second launch, or the tray's Open
    assert rig.window.isVisible() and QApplication.quitOnLastWindowClosed() is True


def test_keep_working_tells_nothing_if_the_window_were_in_front(rig):
    run_one(rig.line)
    rig.answer = "keep"
    rig.window.close()
    rig.popups.clear()
    rig.window.show()
    rig.window._window_active = lambda: True
    rig.window._hide_to_tray()  # a window that is somehow still in front: the board shows it already
    assert rig.popups == []


def test_quit_now_marks_clean_close_and_ends_worker(store_rig):
    rig = store_rig
    first = run_one(rig.line)
    rig.line.add(OTHER, "")
    rig.line.set_step(first.id, "transcribe")
    rig.answer = "quit"
    rig.window.close()
    assert rig.quitting.is_set()  # set before the line is touched: the worker records nothing from here on
    assert rig.line.meta_get("closed_cleanly") == "1"
    snapshot = rig.line.snapshot()
    assert snapshot.current is None and snapshot.failed == []
    assert [(i.url, i.state, i.step, i.interrupted) for i in snapshot.waiting] == [
        (LINK, "waiting", "", 0), (OTHER, "waiting", "", 0)]  # back at the front, and not counted as a stop
    assert rig.quits == [1]
    assert not rig.window._timer.isActive()


def test_quitting_leaves_a_run_the_worker_ends_unrecorded(store_rig, monkeypatch):
    """The worker sees its programs end when the process does: that must not become a failure."""
    rig = store_rig
    failures, finished = [], []
    entered, release = threading.Event(), threading.Event()

    def process(entry, ctx):
        entered.set()
        release.wait(10)
        raise StepFailed("transcribe", "The program ended.")
    monkeypatch.setattr(worker, "process", process)
    ctx = worker.Context(None, None, rig.line, date.today, lambda *a: None,
                         on_failed=lambda *a: failures.append(a), quitting=rig.quitting)
    results = []
    thread = threading.Thread(target=lambda: results.append(worker.work_one(ctx, finished.append)))
    rig.line.add(LINK, "")
    thread.start()
    assert entered.wait(10)
    rig.answer = "quit"
    rig.window.close()
    release.set()
    thread.join(10)
    assert not thread.is_alive() and results == [False]
    assert failures == [] and finished == []
    snapshot = rig.line.snapshot()
    assert [(i.state, i.interrupted) for i in snapshot.waiting] == [("waiting", 0)] and snapshot.failed == []


def test_without_the_quit_a_failure_is_still_recorded(store_rig, monkeypatch):
    """The same run with no quit: the failure is recorded as always (the guard is the quit and nothing else)."""
    rig = store_rig
    failures = []
    monkeypatch.setattr(worker, "process", lambda entry, ctx: (_ for _ in ()).throw(StepFailed("download", "No.")))
    ctx = worker.Context(None, None, rig.line, date.today, lambda *a: None, on_failed=lambda *a: failures.append(a),
                         quitting=threading.Event())
    rig.line.add(LINK, "")
    assert worker.work_one(ctx, lambda outcome: None) is True
    assert failures == [(LINK, "download", "No.")] and len(rig.line.snapshot().failed) == 1


def test_work_one_takes_nothing_once_quitting_and_returns_one_it_took_in_the_gap(store_rig, monkeypatch):
    rig = store_rig
    called = []
    monkeypatch.setattr(worker, "process", lambda entry, ctx: called.append(entry) or None)
    quitting = threading.Event()
    ctx = worker.Context(None, None, rig.line, date.today, lambda *a: None, quitting=quitting)
    rig.line.add(LINK, "")
    quitting.set()
    assert worker.work_one(ctx, lambda outcome: None) is False  # not even taken
    assert called == [] and [i.state for i in rig.line.snapshot().waiting] == ["waiting"]

    # the quit comes between taking the link and starting it: the link goes back, whole
    quitting2 = threading.Event()
    taken = rig.line.next
    rig.line.next = lambda: (lambda entry: (quitting2.set(), entry)[1])(taken())
    ctx2 = worker.Context(None, None, rig.line, date.today, lambda *a: None, quitting=quitting2)
    assert worker.work_one(ctx2, lambda outcome: None) is False
    assert called == []
    snapshot = rig.line.snapshot()
    assert snapshot.current is None and [i.state for i in snapshot.waiting] == ["waiting"]


def test_worker_loop_stops_and_does_no_backup_work_once_quitting(store_rig, monkeypatch):
    rig = store_rig
    settled = []
    monkeypatch.setattr(worker, "update_ytdlp", lambda tools: None)

    class Backup:
        def __init__(self, ctx):
            pass

        def settle(self, *a, **k):
            settled.append(1)

        def filed(self):
            pass
    monkeypatch.setattr(worker, "_Backup", Backup)
    monkeypatch.setattr(worker, "process", lambda entry, ctx: worker.Outcome("duplicate", None, "", "A", "tiktok"))
    quitting = threading.Event()
    ctx = worker.Context(None, None, rig.line, date.today, lambda *a: None, quitting=quitting)
    rig.line.add(LINK, "")
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        assert len(naps) < 5, "the loop did not stop"

    worker.worker_loop(ctx, lambda outcome: quitting.set(), sleep=sleep)  # the quit comes as the link ends
    assert settled == [1]  # only the one at start: no commit or push while the app is going down
    assert rig.line.snapshot().waiting == [] and rig.line.snapshot().current is None


class _CountingBackup:
    settled: list[dict] = []

    def __init__(self, ctx):
        pass

    def settle(self, *a, **k):
        _CountingBackup.settled.append(k)

    def filed(self):
        pass


def test_no_backup_starts_when_the_quit_comes_while_the_loop_is_busy(store_rig, monkeypatch):
    """A link ended, so the loop is 'busy'; the next ``work_one`` returns False because the app is quitting, which
    the loop must not take for an empty line (that would commit and push while the app goes down)."""
    rig = store_rig
    _CountingBackup.settled = []
    monkeypatch.setattr(worker, "update_ytdlp", lambda tools: None)
    monkeypatch.setattr(worker, "_Backup", _CountingBackup)
    monkeypatch.setattr(worker, "process", lambda entry, ctx: worker.Outcome("duplicate", None, "", "A", "tiktok"))
    quitting = threading.Event()
    ctx = worker.Context(None, None, rig.line, date.today, lambda *a: None, quitting=quitting)
    rig.line.add(LINK, "")
    rig.line.add(OTHER, "")
    taken = rig.line.next
    calls = []

    def next_then_quit():  # the second look at the line is the one the quit lands in
        calls.append(1)
        if len(calls) == 2:
            quitting.set()
        return taken()
    rig.line.next = next_then_quit
    naps = []

    def sleep(seconds):
        naps.append(seconds)
        assert len(naps) < 5, "the loop did not stop"
    worker.worker_loop(ctx, lambda outcome: None, sleep=sleep)
    assert _CountingBackup.settled == [{"at_start": True}]  # the one at start, and no other
    assert [i.url for i in rig.line.snapshot().waiting] == [OTHER] and rig.line.snapshot().current is None


def test_no_start_up_backup_when_the_quit_came_during_the_start(store_rig, monkeypatch):
    rig = store_rig
    _CountingBackup.settled = []
    quitting = threading.Event()
    monkeypatch.setattr(worker, "update_ytdlp", lambda tools: quitting.set())  # the quit lands during the update
    monkeypatch.setattr(worker, "_Backup", _CountingBackup)
    ctx = worker.Context(None, None, rig.line, date.today, lambda *a: None, quitting=quitting)
    worker.worker_loop(ctx, lambda outcome: None, sleep=lambda s: pytest.fail("the loop should not run"))
    assert _CountingBackup.settled == []


def test_tray_quit_goes_through_the_same_question(rig):
    run_one(rig.line)
    rig.answer = "cancel"
    rig.tray.quitAction.trigger()
    assert rig.asked == [(1, 0)] and rig.quits == [] and rig.window.isVisible()
    rig.answer = "quit"
    rig.tray.quitAction.trigger()
    assert rig.quits == [1] and rig.line.snapshot().current is None


def test_tray_quit_while_idle_quits_with_the_window_hidden(rig):
    rig.window.hide()
    rig.tray.quitAction.trigger()
    assert rig.asked == [] and rig.quits == [1] and rig.line.meta_get("closed_cleanly") == "1"


def test_tray_open_and_a_click_on_a_notification_show_the_window(rig):
    rig.window.hide()
    QApplication.setQuitOnLastWindowClosed(False)
    rig.tray.openAction.trigger()
    assert rig.window.isVisible() and QApplication.quitOnLastWindowClosed() is True
    rig.window.hide()
    rig.tray.popup("A link needs you", "x: y", "needs")
    rig.tray.messageClicked.emit()
    assert rig.window.isVisible()


def test_second_launch_while_hidden_shows_the_window(rig):
    rig.window.hide()
    QApplication.setQuitOnLastWindowClosed(False)
    rig.window.bring_to_front()
    assert rig.window.isVisible() and QApplication.quitOnLastWindowClosed() is True
    rig.window.showMinimized()
    rig.window.bring_to_front()
    assert rig.window.isVisible() and not rig.window.isMinimized()


def test_a_notification_opens_the_part_that_needs_you(qtbot, rig):
    for number in range(12):
        rig.line.add(f"https://example.com/{number}", "")
        failing = rig.line.next()
        rig.line.fail(failing.id, "download", "The download could not start.")
    rig.window.resize(1040, 760)
    qtbot.waitUntil(lambda: not rig.window._narrow)
    rig.window._poll()
    bar = rig.window._needs.scroll.verticalScrollBar()
    qtbot.waitUntil(lambda: bar.maximum() > 0)
    bar.setValue(bar.maximum())
    rig.window.open_at("board")
    assert bar.value() == bar.maximum()  # the board: nothing moves
    rig.window.open_at("needs")
    assert bar.value() == 0  # wide: the Needs you list is scrolled into view
    rig.window.resize(450, 700)
    qtbot.waitUntil(lambda: rig.window._narrow)
    rig.window._select_tab("waiting")
    rig.window.hide()
    rig.window.open_at("needs")
    assert rig.window.isVisible() and rig.window._tab == "needs" and rig.window._needs.isVisible()


def test_the_window_tells_the_tray_what_is_going_on(rig):
    rig.window._tray_poll()
    assert rig.tray.state == "idle" and rig.tray.toolTip() == "Transcript Shelf: Idle. Nothing waiting."
    entry = run_one(rig.line)
    rig.line.add(OTHER, "")
    rig.box.set(Progress("transcribe", 0.0, 886, at=563.0, of=886.0))
    rig.window._tray_poll()
    assert rig.tray.state == "working"
    assert rig.tray.toolTip() == "Transcript Shelf: Transcribing 9:23 of 14:46 · 1 waiting"
    rig.line.fail(entry.id, "download", "x")
    rig.box.set(None)
    rig.line.remove(rig.line.snapshot().waiting[0].id)
    rig.window._tray_poll()
    assert rig.tray.state == "needs" and rig.tray.toolTip() == "Transcript Shelf: 1 needs you · nothing running"


def test_all_done_is_told_once_when_the_window_is_behind(rig):
    rig.window._tray_poll()
    entry = run_one(rig.line)
    rig.window._tray_poll()
    rig.line.done(entry.id, FiledNote("tiktok/a.md", "A", "tiktok", (), rig.wall()))
    rig.box.set_backup(BackupState("up_to_date"))
    rig.window._tray_poll()
    assert rig.popups == []  # empty, but given a moment to see the backup
    rig.clock.now += 2.0
    rig.window._tray_poll()
    rig.window._tray_poll()
    assert rig.popups == [("All done", "1 filed. Backup up to date.")]


def test_all_done_is_not_told_while_the_window_is_in_front(rig):
    rig.window._window_active = lambda: True
    rig.window._tray_poll()
    entry = run_one(rig.line)
    rig.window._tray_poll()
    rig.line.done(entry.id, FiledNote("tiktok/a.md", "A", "tiktok", (), rig.wall()))
    rig.window._tray_poll()
    rig.clock.now += 2.0
    rig.window._tray_poll()
    assert rig.popups == []


def test_a_new_failure_is_told_at_once_when_other_links_wait(rig):
    rig.window._tray_poll()
    first = run_one(rig.line)
    rig.line.add(OTHER, "")
    rig.window._tray_poll()
    rig.line.fail(first.id, "download", "The download could not start.")
    rig.line.next()
    rig.window._tray_poll()
    rig.window._tray_poll()
    assert rig.popups == [("A link needs you", "a TikTok link: The download could not start.")]


PHONE_REFUSED = ("Phone inbox", "The laptop key was refused, so shares are not being collected. They are safe on GitHub.")


class Checks:
    """An inbox checker that answers from a list, one outcome for each look the window takes."""

    def __init__(self):
        self.answers: list = []

    def trigger(self):
        pass

    def poll(self, now):
        return self.answers.pop(0) if self.answers else None

    def say(self, problem):
        """The next check ends with ``problem`` (None: it listed fine); ``"no key"`` and ``"no inbox"`` for those."""
        from transcript_shelf.inbox import Collected, Outcome
        if problem == "no inbox":
            self.answers.append(Outcome(False, False, "", None))
        elif problem == "no key":
            self.answers.append(Outcome(True, False, "o/i", None))
        else:
            self.answers.append(Outcome(True, True, "o/i", Collected(0, 0, (), problem)))


@pytest.fixture
def phone_rig(rig):
    rig.checks = Checks()
    rig.window._inbox = rig.checks
    rig.line.received_since = lambda at: 0  # the memory line has no receipts (the phone's count is the stored line's)
    return rig


def a_check(rig, problem):
    rig.checks.say(problem)
    rig.window._poll()


def test_the_phone_key_newly_refused_is_one_notification_and_clicking_it_shows_needs_you(phone_rig):
    a_check(phone_rig,"refused")
    assert phone_rig.popups == [PHONE_REFUSED]
    assert "phone" in phone_rig.window.notices.keys()  # the board's notice is there as well
    clicked = []
    phone_rig.tray.notificationClicked.connect(clicked.append)
    phone_rig.tray.messageClicked.emit()  # a click on it
    assert clicked == ["needs"]  # opens the window on Needs you, like the other "needs you" notifications


def test_the_phone_key_refused_is_told_once_until_a_check_that_was_not_refused_comes_between(phone_rig):
    a_check(phone_rig,"refused")
    a_check(phone_rig,"refused")
    a_check(phone_rig,"refused")
    assert phone_rig.popups == [PHONE_REFUSED]  # still refused: not again
    a_check(phone_rig,None)  # a check that listed fine
    a_check(phone_rig,"refused")  # and refused anew: told again
    assert phone_rig.popups == [PHONE_REFUSED, PHONE_REFUSED]


@pytest.mark.parametrize("between", ["offline", "busy", "unreachable", "public", "no key", "no inbox"])
def test_any_check_that_was_not_refused_counts_as_between(phone_rig, between):
    a_check(phone_rig,"refused")
    a_check(phone_rig,between)
    a_check(phone_rig,"refused")
    assert phone_rig.popups == [PHONE_REFUSED, PHONE_REFUSED]


@pytest.mark.parametrize("problem", ["offline", "busy", "unreachable", "public", "cant_close", None, "no key", "no inbox"])
def test_nothing_but_a_refused_key_is_told_through_the_tray(phone_rig, problem):
    a_check(phone_rig,problem)
    assert phone_rig.popups == []


def test_the_phone_key_refused_is_not_told_while_the_window_is_in_front(phone_rig):
    phone_rig.window._window_active = lambda: True
    a_check(phone_rig,"refused")
    assert phone_rig.popups == [] and "phone" in phone_rig.window.notices.keys()  # the board shows it
    a_check(phone_rig,"refused")
    phone_rig.window._window_active = lambda: False
    a_check(phone_rig,"refused")
    assert phone_rig.popups == []  # it was refused already when the window went behind: told by the board, not again
    a_check(phone_rig,None)
    a_check(phone_rig,"refused")
    assert phone_rig.popups == [PHONE_REFUSED]


def test_a_window_with_no_tray_still_shows_the_refused_key_on_the_board(qtbot, tmp_path):
    rig = Rig(qtbot, tmp_path, MemoryLine())
    rig.window.attach_tray(None, Notifier(), None, lambda: None)  # no system tray: nowhere to notify
    rig.checks = Checks()
    rig.window._inbox = rig.checks
    rig.line.received_since = lambda at: 0
    a_check(rig, "refused")
    assert rig.popups == [] and "phone" in rig.window.notices.keys()


def test_the_stuck_signal_reaches_the_tray_through_the_progress_box(rig):
    """The window takes ``take_stuck()`` once and gives it to both the board notice and the tray."""
    from transcript_shelf import captions
    from transcript_shelf.progress import failed_reporter
    rig.window.hide()
    rig.window._poll()
    first = run_one(rig.line)
    rig.line.add(OTHER, "")
    rig.window._poll()
    message = captions.UNSTOPPABLE_MESSAGE + " The audio is kept."
    rig.line.fail(first.id, "transcribe", message)
    failed_reporter(rig.box)(first.url, "transcribe", message)  # the worker's own report: sets the stuck signal
    rig.line.next()
    rig.window._poll()
    assert "stuck" in rig.window.notices.keys()  # the board notice still comes from the same signal
    assert rig.popups == [("A link needs you", tray.UNSTOPPABLE_BODY)]
    rig.window._poll()
    assert len(rig.popups) == 1  # the signal was taken once; nothing again


def test_the_last_links_stuck_run_is_one_notification_with_instructions_in_the_window(rig):
    from transcript_shelf import captions
    from transcript_shelf.progress import failed_reporter
    rig.window.hide()
    rig.window._poll()
    only = run_one(rig.line)
    rig.window._poll()
    message = captions.UNSTOPPABLE_MESSAGE + " The audio is kept."
    rig.line.fail(only.id, "transcribe", message)
    failed_reporter(rig.box)(only.url, "transcribe", message)
    rig.box.set_backup(BackupState("up_to_date"))
    rig.window._poll()
    rig.clock.now += 2.0
    rig.window._poll()
    assert len(rig.popups) == 1
    title, body = rig.popups[0]
    assert title == "All done" and "could not be stopped" in body and "1 needs you" in body


def test_a_notification_never_shows_a_signed_link_in_the_window(rig):
    signed = "https://user:pw@www.youtube.com/watch?v=abc&X-Amz-Signature=TOKEN123#frag456"
    rig.window.hide()
    rig.window._poll()
    first = run_one(rig.line, signed)
    rig.line.add(OTHER, "")
    rig.window._poll()
    rig.line.fail(first.id, "download", "The download could not start.")
    rig.line.next()
    rig.window._poll()
    assert rig.popups == [("A link needs you", "a YouTube link: The download could not start.")]


def test_keep_working_from_an_already_hidden_window_sends_nothing(rig):
    run_one(rig.line)
    rig.answer = "keep"
    rig.window.close()  # visible to hidden: told once
    assert len(rig.popups) == 1
    rig.popups.clear()
    rig.tray.quitAction.trigger()  # the tray's Quit while hidden, and Keep working again
    assert rig.asked[-1] == (1, 0) and rig.popups == []
    assert not rig.window.isVisible()


def test_the_window_is_not_active_when_hidden_or_minimised(rig):
    del rig.window._window_active  # the real check
    rig.window.hide()
    assert rig.window._window_active() is False
    rig.window.showMinimized()
    assert rig.window._window_active() is False


# ---- carrying on ----------------------------------------------------------------------------------------------

def test_put_back_returns_a_running_link_to_the_front(line):
    first = run_one(line)
    line.add(OTHER, "")
    line.set_step(first.id, "transcribe")
    line.set_audio(first.id, "a.mp3")
    assert line.put_back(first.id) is True
    snapshot = line.snapshot()
    assert snapshot.current is None
    assert [(i.url, i.state, i.step, i.interrupted, i.audio, i.attempts) for i in snapshot.waiting] == [
        (LINK, "waiting", "", 0, "a.mp3", 1), (OTHER, "waiting", "", 0, None, 0)]
    assert line.next().url == LINK  # and it is the one taken next
    assert line.put_back(first.id) is True  # running again: put back again


def test_put_back_keeps_a_new_link_behind_it_and_leaves_interrupted_alone(line):
    first = run_one(line)
    line.add(OTHER, "")
    line.put_back(first.id)
    line.add(THIRD, "")
    assert [i.url for i in line.snapshot().waiting] == [LINK, OTHER, THIRD]


def test_put_back_refuses_anything_that_is_not_running(line):
    line.add(LINK, "")
    [waiting] = line.snapshot().waiting
    assert line.put_back(waiting.id) is False  # waiting
    taken = line.next()
    line.fail(taken.id, "download", "x")
    assert line.put_back(taken.id) is False  # failed
    line.add(OTHER, "")
    done = line.next()
    line.done(done.id)
    assert line.put_back(done.id) is False  # done
    assert line.put_back(9999) is False  # no such link
    assert [i.state for i in line.snapshot().failed] == ["failed"] and line.snapshot().waiting == []


def test_put_back_acts_on_the_id_it_is_given(line):
    first = run_one(line)
    line.fail(first.id, "download", "x")
    second = run_one(line, OTHER)  # a newer link is running
    assert line.put_back(first.id) is False
    assert line.snapshot().current.id == second.id  # the newer one was not touched


def test_recover_no_longer_says_a_link_will_run_again(tmp_path):
    db = tmp_path / "line.db"
    first = LineStore(db)
    run_one(first)
    first.close()
    second = LineStore(db)
    assert second.recover() == []  # the window says it, with the link's title
    [waiting] = second.snapshot().waiting
    assert (waiting.state, waiting.interrupted) == ("waiting", 1)
    second.close()


def test_second_stop_goes_to_needs_you(tmp_path):
    db = tmp_path / "line.db"
    first = LineStore(db)
    run_one(first)
    first.close()
    second = LineStore(db)
    second.recover()
    running = second.next()  # starts again once ...
    assert running.interrupted == 1
    second.close()
    third = LineStore(db)  # ... and the tool stops again
    assert third.recover() == ["1 link(s) were stopped twice and are now under Needs you."]
    snapshot = third.snapshot()
    assert snapshot.waiting == [] and snapshot.current is None
    assert [(i.state, i.message) for i in snapshot.failed] == [("failed", "stopped twice while working on it")]
    third.close()


def test_a_deliberate_quit_never_counts_as_a_stop(tmp_path):
    db = tmp_path / "line.db"
    first = LineStore(db)
    entry = run_one(first)
    first.put_back(entry.id)  # Quit now
    first.close()
    second = LineStore(db)
    assert second.recover() == [] and [i.interrupted for i in second.snapshot().waiting] == [0]
    second.next()
    second.close()  # ... then a crash: only now is it a first stop
    third = LineStore(db)
    third.recover()
    assert [(i.state, i.interrupted) for i in third.snapshot().waiting] == [("waiting", 1)]
    third.close()


def test_carrying_on_words():
    running = item(1, title="How I automate client onboarding")
    assert tray.carrying_words(running) == (
        'Carrying on: "How I automate client onboarding" was running when Transcript Shelf stopped, so it starts again. '
        "If it stops again, it goes to Needs you.")
    assert tray.carrying_words(item(2, url="https://www.tiktok.com/@a/video/1")).startswith(
        'Carrying on: "tiktok.com/@a/video/1" was running')
    assert tray.carrying_words(None) is None
    assert tray.carrying_words(item(3, interrupted=1)) is None  # it had stopped before: Needs you, not a restart


# ---- the tag on Now ---------------------------------------------------------------------------------------------

def restarted_store(tmp_path):
    db = tmp_path / "line.db"
    first = LineStore(db)
    run_one(first)
    first.close()
    store = LineStore(db)
    store.recover()
    return store


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_restarted_link_tagged(qtbot, tmp_path, qapp, mode):
    theme.apply(qapp, mode)
    store = restarted_store(tmp_path)
    rig = Rig(qtbot, tmp_path, store)
    assert not rig.window.nowTag.isVisible()  # waiting: not on Now yet
    store.next()
    rig.window._poll()
    tag = rig.window.nowTag
    assert tag.isVisible() and tag.text() == "STARTED AGAIN AFTER A STOP"
    t = theme.TOKENS[mode]
    image = tag.grab().toImage()
    assert _count(image, t["accentLine"], 3) > 0 and _count(image, t["sel"], 3) > 0  # the line border and the fill
    assert tag.height() == 20
    store.done(store.snapshot().current.id)
    rig.window._poll()
    assert not tag.isVisible()  # goes when it finishes
    store.close()


def test_a_link_never_stopped_has_no_tag(qtbot, tmp_path):
    rig = Rig(qtbot, tmp_path, MemoryLine())
    run_one(rig.line)
    rig.window._poll()
    assert not rig.window.nowTag.isVisible()


def test_the_tag_sits_right_of_now_and_in_its_own_row_when_narrow(qtbot, tmp_path):
    store = restarted_store(tmp_path)
    rig = Rig(qtbot, tmp_path, store)
    store.next()
    rig.window._poll()
    window = rig.window
    qtbot.waitUntil(lambda: not window._narrow)
    label, tag = window.nowLabel, window.nowTag

    def top(widget):
        return widget.mapTo(window.nowPanel, widget.rect().topLeft())
    assert top(tag).x() > top(label).x() + label.width() - 1 and abs(top(tag).y() - top(label).y()) < 6
    window.resize(400, 700)
    qtbot.waitUntil(lambda: window._narrow)
    window._poll()
    qtbot.waitUntil(lambda: top(tag).y() >= top(label).y() + label.height())  # its own row under NOW
    assert top(tag).x() + tag.width() <= window.nowPanel.width()  # and whole inside the panel at 400 px
    window.resize(1040, 760)
    qtbot.waitUntil(lambda: not window._narrow)
    window._poll()
    qtbot.waitUntil(lambda: abs(top(tag).y() - top(label).y()) < 6)  # back beside NOW
    store.close()


# ---- screenshots (only when TRANSCRIPT_SHELF_SHOTS names a folder) -------------------------------------------------

@pytest.mark.skipif(not SHOTS, reason="screenshots are taken by the builder, not by the suite")
@pytest.mark.parametrize("mode", ["dark", "light"])
def test_take_screenshots(qtbot, tmp_path, qapp, mode):
    folder = Path(SHOTS)
    folder.mkdir(parents=True, exist_ok=True)
    theme.apply(qapp, mode)
    for state in ("idle", "working", "needs"):
        for size in (16, 20, 24, 32):
            for taskbar in ("dark", "light", "contrast"):  # high contrast: Windows' "Night sky" text on black
                flat = QPixmap(size, size)  # on a taskbar's own colour, then enlarged without smoothing
                flat.fill(QColor({"light": "#F3F3F3", "dark": "#202020", "contrast": "#000000"}[taskbar]))
                painter = QPainter(flat)
                painter.drawPixmap(0, 0, icon_pixmap(state, size, taskbar == "light",
                                                     high_contrast="#FFFFFF" if taskbar == "contrast" else None))
                painter.end()
                flat.scaled(size * 8, size * 8, Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.FastTransformation).save(
                    str(folder / f"tray-{state}-{size}px-{taskbar}-taskbar.png"))
    icon = TrayIcon()
    for state, words in (("idle", IDLE_WORDS), ("working", "Transcribing 9:23 of 14:46 · 2 waiting"),
                         ("needs", "1 needs you · nothing running")):
        icon.set_state(state, words)
        menu = icon.contextMenu()
        menu.show()  # offscreen: it is not drawn anywhere real
        qtbot.wait(30)
        menu.grab().save(str(folder / f"tray-menu-{state}-{mode}.png"))
        menu.hide()
    box = CloseQuestion(1, 2)
    qtbot.addWidget(box)
    box.show()
    box.grab().save(str(folder / f"close-question-{mode}.png"))
    store = restarted_store(tmp_path)
    rig = Rig(qtbot, tmp_path, store)
    store.add(OTHER, "")
    rig.window.resize(1040, 760)
    entry = store.next()
    store.set_info(entry.id, "How I automate client onboarding", "tiktok")
    rig.box.set_info("How I automate client onboarding", "tiktok")
    rig.box.set(Progress("transcribe", 0.0, 886, at=563.0, of=886.0))
    rig.window._poll()
    rig.window.show_reply(tray_reply(entry))
    qtbot.wait(60)
    rig.window.grab().save(str(folder / f"window-started-again-{mode}.png"))
    rig.window.resize(420, 700)
    qtbot.waitUntil(lambda: rig.window._narrow)
    rig.window._poll()
    qtbot.wait(60)
    rig.window.grab().save(str(folder / f"window-started-again-narrow-{mode}.png"))
    rig.window.nowTag.grab().save(str(folder / f"tag-{mode}.png"))
    store.close()


def tray_reply(entry):
    from transcript_shelf.progress import Reply
    return Reply("plain", tray.carrying_words(item(entry.id, title="How I automate client onboarding")))


# ---- closing keeps the app running in the tray (2026-12-11, CLOSE_TO) -------------------------------------------------

@pytest.fixture
def tray_rig(qtbot, tmp_path):
    return Rig(qtbot, tmp_path, MemoryLine(), close_to="tray")


def assert_kept_running(rig):
    assert not rig.window.isVisible()  # hidden, not closed
    assert rig.asked == [] and rig.quits == [] and not rig.quitting.is_set()  # never asked, nothing ended
    assert rig.window._timer.isActive()  # still polling the line and the phone inbox
    assert QApplication.quitOnLastWindowClosed() is False
    assert rig.line.meta_get("closed_cleanly") != "1"


def test_closing_while_idle_keeps_the_app_running_in_the_tray(tray_rig):
    tray_rig.window.close()
    assert_kept_running(tray_rig)
    assert tray_rig.popups == [("Still running in the tray", IN_TRAY_BODY)]
    assert tray_rig.line.meta_get("told_tray") == "1"
    tray_rig.window.bring_to_front()  # the tray's Open, or the second launch
    assert tray_rig.window.isVisible() and QApplication.quitOnLastWindowClosed() is True


def test_the_tray_notice_is_told_once_ever(qtbot, tmp_path, tray_rig):
    tray_rig.window.close()
    tray_rig.window.bring_to_front()
    tray_rig.window.close()
    assert tray_rig.popups == [("Still running in the tray", IN_TRAY_BODY)]  # the second hide says nothing
    later = Rig(qtbot, tmp_path, tray_rig.line, close_to="tray")  # the next open, on the same line
    later.window.close()
    assert later.popups == [] and not later.window.isVisible()


def test_closing_while_busy_hides_without_asking_and_says_still_working(tray_rig):
    tray_rig.line.meta_set("told_tray", "1")  # told on an earlier day
    run_one(tray_rig.line)
    tray_rig.window.close()
    assert_kept_running(tray_rig)
    assert tray_rig.popups == [("Still working", STILL_WORKING_BODY)]


def test_the_first_busy_close_tells_the_tray_notice_alone(tray_rig):
    run_one(tray_rig.line)
    tray_rig.window.close()
    assert_kept_running(tray_rig)
    assert tray_rig.popups == [("Still running in the tray", IN_TRAY_BODY)]  # one notification, not two


def test_the_tray_notice_waits_for_a_hide_it_can_be_told_on(tray_rig):
    tray_rig.window._window_active = lambda: True  # somehow still in front: nothing is told, so nothing is marked
    tray_rig.window.close()
    assert tray_rig.popups == [] and tray_rig.line.meta_get("told_tray") is None


def test_the_tray_quit_still_asks_while_busy_with_the_tray_setting(tray_rig):
    run_one(tray_rig.line)
    tray_rig.answer = "cancel"
    tray_rig.tray.quitAction.trigger()
    assert tray_rig.asked == [(1, 0)] and tray_rig.quits == []
    assert tray_rig.window.isVisible()  # Cancel: as it was
    tray_rig.answer = "quit"
    tray_rig.tray.quitAction.trigger()
    assert tray_rig.quits == [1] and tray_rig.quitting.is_set()


def test_the_tray_quit_while_idle_quits_with_the_tray_setting(tray_rig):
    tray_rig.window.close()  # in the tray
    tray_rig.tray.quitAction.trigger()
    assert tray_rig.asked == [] and tray_rig.quits == [1] and tray_rig.quitting.is_set()
    assert tray_rig.line.meta_get("closed_cleanly") == "1"


def test_closing_after_the_tray_quit_was_cancelled_still_keeps_running(tray_rig):
    run_one(tray_rig.line)
    tray_rig.answer = "cancel"
    tray_rig.tray.quitAction.trigger()  # the tray's Quit, cancelled: the window's own close is not the tray's after it
    tray_rig.window.close()
    assert tray_rig.asked == [(1, 0)] and not tray_rig.window.isVisible() and tray_rig.quits == []


def test_no_readable_settings_means_the_tray_default(qtbot, tmp_path):
    rig = Rig(qtbot, tmp_path, MemoryLine(), close_to=None)
    rig.window.close()
    assert_kept_running(rig)


def test_the_quit_setting_keeps_the_task_9_behaviour(qtbot, tmp_path):
    rig = Rig(qtbot, tmp_path, MemoryLine(), close_to="quit")
    rig.window.close()
    assert rig.quits == [1] and rig.popups == []


def test_without_a_tray_closing_quits_whatever_the_setting(qtbot, tmp_path):
    settings = settings_closing_to(tmp_path, "tray")
    window = MainWindow(MemoryLine(), ProgressBox(), [], False, [].append, tmp_path / "home", tmp_path / "transcripts",
                        poll_ms=20, settings_now=lambda: settings)
    qtbot.addWidget(window)
    window.show()
    quits: list[int] = []
    quitting = threading.Event()
    window.attach_tray(None, Notifier(), quitting, lambda: quits.append(1))
    window.close()
    assert quits == [1] and quitting.is_set()  # nowhere to keep running


def test_the_app_ending_with_the_window_in_the_tray_is_a_clean_close(qtbot, tmp_path):
    store = LineStore(tmp_path / "line.db")
    try:
        rig = Rig(qtbot, tmp_path, store, close_to="tray")
        running = run_one(store)
        rig.window.close()  # in the tray, a link running
        rig.window.end_with_the_app()  # Windows ends the session: Qt says the app is about to quit
        assert rig.quitting.is_set() and rig.quits == []  # the worker is told; the app is ending already
        assert store.meta_get("closed_cleanly") == "1"  # the next open does not say "closed unexpectedly"
        snapshot = store.snapshot()
        assert snapshot.current is None and [w.id for w in snapshot.waiting] == [running.id]  # put back, not a stop
        assert not rig.tray.isVisible()
    finally:
        store.close()


@pytest.mark.parametrize("busy", [False, True])
def test_a_close_while_windows_ends_the_session_quits_cleanly_without_hiding_or_asking(tray_rig, monkeypatch, busy):
    """Review finding F1: Qt closes each visible window when Windows shuts down or signs out, and a window that ignores
    its close cancels it; so then the window quits (the running link put back, the close marked clean)."""
    if busy:
        run_one(tray_rig.line)
    monkeypatch.setattr(QApplication, "isSavingSession", lambda self: True)
    tray_rig.window.close()
    assert tray_rig.asked == [] and tray_rig.popups == []
    assert tray_rig.quits == [1] and tray_rig.quitting.is_set()
    assert tray_rig.line.meta_get("closed_cleanly") == "1" and tray_rig.line.snapshot().current is None


def test_the_app_ending_after_a_quit_does_nothing_more(tray_rig):
    tray_rig.tray.quitAction.trigger()
    assert tray_rig.quits == [1]
    tray_rig.window.end_with_the_app()
    assert tray_rig.quits == [1]  # the quit already did it all, once
