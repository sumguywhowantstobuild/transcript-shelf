"""The two pages inside Settings that guide a key into place: Phone setup (six steps and the inbox and laptop key of this
laptop) and Renew keys (four steps). Offscreen Qt. GitHub is always a fake passed in; the Credential Manager is the
per-test one the autouse fixture swaps in; the background thread is the real one. The window's side (the line's receipts,
Check now, the countdown) is a small recorder, except in the tests that open the pages through the real window, a real line
file and the real inbox checks.

Every key is the ``canary`` fixture: a key-shaped value made fresh for each test, so no literal key is in this file."""

import gc
import logging
import os
import threading
import time
import weakref
from datetime import date
from pathlib import Path

import pytest
from fake_github import NOT_FOUND, FakeGitHub, response
from fake_inbox import FakeInbox, issue
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QLineEdit, QPushButton, QScrollArea, QWidget
from test_theme import contrast
from test_window import Clock, wait_for

from transcript_shelf import credential, net, opener, phone_screen, proc, resources, settings_screen, theme
from transcript_shelf.background import Background
from transcript_shelf.inbox import InboxChecks
from transcript_shelf.linestore import LineStore
from transcript_shelf.progress import ProgressBox
from transcript_shelf.proc import Result
from transcript_shelf.settings import SettingsError, file_stamp, load_settings
from transcript_shelf.settings_screen import SettingsScreen
from transcript_shelf.window import MainWindow

TODAY = date(2026, 11, 20)
INBOX = "someone/inbox"
INBOX_PATH = "/repos/someone/inbox"
ISSUES_PATH = "/repos/someone/inbox/issues?per_page=1"
LINK_A = "https://vm.tiktok.com/ZMmadeup1/"
GUIDE = "https://github.com/sumguywhowantstobuild/transcript-shelf/blob/main/docs/PHONE.md"
WIDTHS = (400, 480, 900)


@pytest.fixture(autouse=True)
def look(qapp):
    theme.apply(qapp, "dark")
    yield
    theme.apply(qapp, "dark")


@pytest.fixture
def bg():
    thread = Background()
    yield thread
    thread.stop()


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def github():
    return FakeGitHub({("GET", INBOX_PATH): response(200, {"private": True}),
                       ("GET", ISSUES_PATH): response(200, [])})


class FakeLink:
    """What the window gives the pages, kept in memory and recorded: the line's meta values and receipts, Check now, whether a
    check is out, the seconds to the next one, the board's phone problem words and reminder sentence, what was opened."""

    def __init__(self) -> None:
        self.meta: dict[str, str] = {}
        self.receipts: list[float] = []
        self.now = 5000.0
        self.checking = False
        self.seconds: float | None = 240.0
        self.problem = ""
        self.reminder = ""
        self.listed = 0  # the checks that have finished having read the inbox's list
        self.checks = 0
        self.opened: list = []
        self.open_error: Exception | None = None

    def check_now(self) -> None:
        self.checks += 1

    def open_outside(self, target) -> None:
        if self.open_error is not None:
            raise self.open_error
        self.opened.append(target)

    def attach(self, screen: SettingsScreen) -> None:
        screen.attach_phone(
            meta_get=self.meta.get, meta_set=self.meta.__setitem__,
            received_since=lambda at: sum(1 for each in self.receipts if each >= at), check_now=self.check_now,
            checking=lambda: self.checking, next_check_in=lambda: self.seconds, problem=lambda: self.problem,
            reminder=lambda: self.reminder, open_outside=self.open_outside, wall=lambda: self.now,
            listed=lambda: self.listed)


@pytest.fixture
def link():
    return FakeLink()


def write_file(home: Path, text: str) -> None:
    (home / "settings.env").write_bytes(text.encode("utf-8"))


def read_file(home: Path) -> str:
    return (home / "settings.env").read_bytes().decode("utf-8")


@pytest.fixture
def saved():
    """What ``on_saved`` was told, in order."""
    return []


@pytest.fixture
def make(qtbot, tmp_path, home, bg, github, link, saved):
    kept: list[SettingsScreen] = []  # a screen nobody else holds would be deleted with its pages: tests use ``phone(make())``

    def build(text: str | None = "", **overrides) -> SettingsScreen:
        if text is not None:
            write_file(home, text)
        settings = load_settings(home, {"USERPROFILE": str(tmp_path / "profile")})
        options = dict(submit=bg.submit, github=github, git=lambda *a, **k: Result(128, "", ""), which=lambda name: None,
                       today=lambda: TODAY, ask_unsaved=lambda parent: "cancel", ask_replace=lambda parent: False,
                       choose_folder=lambda parent, start: "", poll_ms=10, on_saved=lambda changes: saved.append(changes))
        options.update(overrides)
        screen = SettingsScreen(home, settings, **options)
        qtbot.addWidget(screen)
        screen.resize(900, 800)
        screen.show()
        screen.left = []
        screen.leave.connect(screen.left.append)
        link.attach(screen)
        kept.append(screen)
        return screen

    build.kept = kept
    return build


def child(root, kind, name):
    found = root.findChild(kind, name)
    assert found is not None, name
    return found


def text_of(root, name) -> str:
    return child(root, QLabel, name).text()


def phone(screen):
    screen.phoneSetup.click()
    assert screen.phone_page is not None and screen.phone_page.isVisible()
    return screen.phone_page


def renew(screen, origin="settings"):
    screen.show_renew(origin)
    assert screen.renew_page is not None and screen.renew_page.isVisible()
    return screen.renew_page


def settle(qtbot, screen):
    def quiet():
        pages = [page for page in (screen.phone_page, screen.renew_page) if page is not None]
        return not screen.busy() and not any(page.busy() for page in pages)

    qtbot.waitUntil(quiet, timeout=5000)


def click(page, name):
    button = child(page, QPushButton, name)
    assert button.isEnabled(), name
    button.click()


def every_text(root) -> list[str]:
    texts = [w.text() for w in root.findChildren(QLabel)] + [w.text() for w in root.findChildren(QLineEdit)]
    texts += [w.placeholderText() for w in root.findChildren(QLineEdit)] + [w.text() for w in root.findChildren(QPushButton)]
    for w in [root, *root.findChildren(QWidget)]:
        texts += [w.toolTip(), w.statusTip(), w.whatsThis(), w.accessibleName(), w.accessibleDescription()]
    assert len(texts) > 40
    return texts


def type_key(page, key):
    page.phoneKey.setText(key)


# ---- the two ways in from Settings ------------------------------------------------------------------------------------

def test_settings_has_set_up_the_phone_first_in_its_group_and_renew_keys_beside_the_date(make):
    screen = make("")
    group = screen.sections["phone"]
    assert screen.phoneSetup.text() == "Set up the phone…" and screen.keysRenew.text() == "Renew keys…"
    body = group.body
    assert body.itemAt(0).layout().itemAt(0).widget() is screen.phoneSetup
    row = next(body.itemAt(i).layout() for i in range(body.count())
               if body.itemAt(i).layout() is not None and body.itemAt(i).layout().indexOf(screen.expiryEdit) >= 0)
    assert row.indexOf(screen.keysRenew) > row.indexOf(screen.expiryEdit)


def test_the_two_buttons_open_their_pages_in_place_of_the_settings_groups(make):
    screen = make("")
    page = phone(screen)
    assert not screen.saveButton.isVisible() and not screen.sections["phone"].isVisible()
    page.backButton.click()
    assert screen.saveButton.isVisible() and screen.sections["phone"].isVisible()
    screen.keysRenew.click()
    assert screen.renew_page.isVisible() and not screen.saveButton.isVisible()


# ---- Phone setup: the words and the steps -----------------------------------------------------------------------------

STEP_WORDS = {
    1: ("Make the phone key", "PHONE'S BROWSER",
        "Signed in to GitHub: a key for the inbox only, with Issues read and write, lasting 366 days. GitHub shows it "
        "once."),
    2: ("Install HTTP Request Shortcuts", "GOOGLE PLAY OR F-DROID",
        "On Google Play it's called HTTP Request Shortcuts; once installed it shows as HTTP Shortcuts. Free and open source."),
    3: ('Import "Send to Transcript Shelf"', "IN THE APP",
        "Import the ready-made shortcut from the guide, then fill in the inbox name and paste the key into its secret "
        "value. Turn on the app lock. Afterwards copy something else, so the key leaves the clipboard."),
    4: ("Write down when the key expires", "HERE", "The date GitHub showed when you made the key."),
    5: ("Share one post", "PHONE",
        'In TikTok, Facebook, Instagram or X: Share, then "Send to Transcript Shelf". "Saved to inbox" should follow.'),
    6: ("See it arrive here", "HERE",
        "The laptop checks the inbox when the app opens and every 5 minutes while it runs, in the tray too."),
}


def test_the_page_has_the_header_the_this_laptop_block_and_the_six_steps_in_the_canvas_words(make):
    screen = make("")
    page = phone(screen)
    assert text_of(page, "phoneTitle") == "PHONE SETUP"
    assert text_of(page, "phoneProgress") == "0 of 5 done · about 10 minutes, Android"
    assert text_of(page, "phoneLaptopLabel") == "THIS LAPTOP"
    assert page.phoneInbox.placeholderText() == "you/transcript-shelf-inbox" and page.phoneInbox.accessibleName() == "Inbox name"
    assert page.phoneKey.placeholderText() == "Paste the key you made for this laptop"
    assert page.phoneKey.echoMode() == QLineEdit.EchoMode.Password and page.phoneKeyCheck.text() == "Check and save"
    assert page.phoneInboxCopy.text() == "Copy"
    for number, (title, where, text) in STEP_WORDS.items():
        assert text_of(page, f"phoneTitle{number}") == title
        assert text_of(page, f"phoneWhere{number}") == where
        assert text_of(page, f"phoneText{number}").startswith(text), number
    assert page.phoneExpiry.accessibleName() == "Key expiry date"
    assert text_of(page, "phoneExpiryHint") == "One date for both keys; the board reminds you 14 days before."
    assert [child(page, QPushButton, f"phoneGuide{n}").text() for n in (1, 2, 3)] == [
        "Open the guide", "Where to get it", "Get the shortcut"]
    assert [child(page, QPushButton, f"phoneDone{n}").text() for n in range(1, 6)] == ["Mark done"] * 5
    assert page.findChild(QPushButton, "phoneDone6") is None  # the last step ticks itself
    assert text_of(page, "phoneHelpLabel") == "IF IT DOESN'T WORK"
    assert text_of(page, "phoneHelp1") == '"Send to Transcript Shelf" isn\'t in the Share menu.'
    assert text_of(page, "phoneHelp1Text") == (
        'Tick "Allow Receiving Value from Share Dialog" on the shared_text variable, and "Show as app shortcut on launcher" '
        "on the shortcut (the guide shows both). The first time, Android may put it under More.")
    assert text_of(page, "phoneHelp2") == '"Key not accepted" on the first share.'
    assert text_of(page, "phoneHelp2Text") == ("The message says whether the key was refused or the inbox can't be found; "
                                               "the guide has both fixes.")


REPLIES = {1: "Phone key made.", 2: "App installed.", 3: "Shortcut imported.", 5: "Share marked done."}


@pytest.mark.parametrize("number", [1, 2, 3, 5])
def test_a_step_ticks_with_mark_done_and_unticks_on_the_second_press(make, number):
    screen = make("")
    page = phone(screen)
    button = child(page, QPushButton, f"phoneDone{number}")
    button.click()
    assert button.text() == "Done" and page.step_done(number) and text_of(page, "phoneReply") == f"› {REPLIES[number]}"
    assert text_of(page, "phoneProgress") == "1 of 5 done · about 10 minutes, Android"
    button.click()
    assert button.text() == "Mark done" and not page.step_done(number) and text_of(page, "phoneReply") == "› Marked not done."
    assert text_of(page, "phoneProgress") == "0 of 5 done · about 10 minutes, Android"


def test_a_done_step_shows_a_tick_and_a_not_done_one_its_number_and_both_have_a_spoken_name(make):
    screen = make("")
    page = phone(screen)
    mark = child(page, QWidget, "phoneMark2")
    before = mark.grab().toImage()
    assert mark.accessibleName() == "Step 2, not done"
    click(page, "phoneDone2")
    after = mark.grab().toImage()
    assert mark.accessibleName() == "Step 2, done" and before != after  # drawn differently, not only coloured
    assert child(page, QPushButton, "phoneDone2").text() == "Done"  # and the button says it in words too


def test_the_marks_of_steps_one_to_five_are_kept_across_a_restart_and_step_six_never_is(make, link):
    link.receipts = [1.0]
    screen = make("")
    page = phone(screen)
    for number in (1, 3, 5):
        click(page, f"phoneDone{number}")
    assert link.meta == {"phone_setup_done": "1,3,5"}  # step 6 ticks itself and is never stored
    again = phone(make(""))  # a restart: a new screen over the same line
    assert [again.step_done(n) for n in range(1, 7)] == [True, False, True, False, True, True]
    assert text_of(again, "phoneProgress") == "3 of 5 done · about 10 minutes, Android"  # step 6 is not counted


@pytest.mark.parametrize("stored", ["x,9,2,2,0,-1", "2,,6,4.5", "٣", "7,8"])
def test_stored_marks_that_are_not_steps_one_to_five_are_ignored(make, link, stored):
    link.meta["phone_setup_done"] = stored
    page = phone(make(""))
    assert [page.step_done(n) for n in range(1, 6)] == [n == 2 and "2" in stored.split(",") for n in range(1, 6)]


# ---- Phone setup: step 4, the date ------------------------------------------------------------------------------------

def test_step_four_saves_the_date_at_once_and_ticks(make, home, saved):
    screen = make("# mine\nINBOX_REPO=someone/inbox\n")
    page = phone(screen)
    page.phoneExpiry.setText("2027-11-11")
    click(page, "phoneDone4")
    assert read_file(home) == "# mine\nINBOX_REPO=someone/inbox\nKEYS_EXPIRE_ON=2027-11-11\n"
    assert page.step_done(4) and text_of(page, "phoneReply") == "› Expiry date saved."
    assert saved == [{"KEYS_EXPIRE_ON": "2027-11-11"}]  # the running window follows it (the reminder)
    page.backButton.click()
    assert screen.expiryEdit.text() == "2027-11-11" and text_of(screen, "expiryDays") == "356 days left"
    assert not screen.has_changes()  # what the page saved is not an unsaved change of Settings


@pytest.mark.parametrize("typed", ["", "soon", "2027-13-40", "2027/11/11", "2026-02-30", " "])
def test_step_four_refuses_a_bad_date_with_settings_words_and_does_not_tick(make, home, saved, typed):
    screen = make("INBOX_REPO=someone/inbox\n")
    page = phone(screen)
    page.phoneExpiry.setText(typed)
    click(page, "phoneDone4")
    assert not page.step_done(4) and child(page, QPushButton, "phoneDone4").text() == "Mark done"
    assert text_of(page, "phoneReply") == "› The expiry date must look like YYYY-MM-DD."
    assert read_file(home) == "INBOX_REPO=someone/inbox\n" and saved == []


@pytest.mark.parametrize("typed, words", [
    ("2026-12-02", "12 days left"), ("2026-11-20", "Expires today"), ("2026-11-17", "Expired 3 days ago"),
    ("", "No date set"), ("soon", "Use the form YYYY-MM-DD"),
])
def test_step_four_shows_the_days_left_in_settings_words(make, typed, words):
    page = phone(make(""))
    page.phoneExpiry.setText(typed)
    assert text_of(page, "phoneExpiryDays") == words


def test_step_four_starts_from_the_saved_date(make):
    page = phone(make("KEYS_EXPIRE_ON=2026-12-02\n"))
    assert page.phoneExpiry.text() == "2026-12-02" and text_of(page, "phoneExpiryDays") == "12 days left"


def test_a_failed_write_of_the_date_says_so_and_does_not_tick(make, home, monkeypatch):
    screen = make("")
    page = phone(screen)

    def broken(*args, **kwargs):
        raise SettingsError("settings.env could not be written")

    monkeypatch.setattr("transcript_shelf.settings_screen.write_values", broken)
    page.phoneExpiry.setText("2027-11-11")
    click(page, "phoneDone4")
    assert not page.step_done(4) and text_of(page, "phoneReply") == "› settings.env could not be written."


# ---- Phone setup: the inbox name and the laptop key -------------------------------------------------------------------

def test_phone_panel_saves_inbox_and_key_after_check(make, qtbot, home, github, canary, saved):
    credential.delete()
    screen = make("# mine\n")
    page = phone(screen)
    github.block = threading.Event()
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    assert github.entered.wait(5)
    assert page.phoneKey.text() == ""  # gone from the field the moment it was pressed, before any answer
    assert read_file(home) == "# mine\n" and credential.load() is None  # nothing is kept before GitHub answered
    github.block.set()
    settle(qtbot, screen)
    assert text_of(page, "phoneKeyResult") == f"Laptop key works: it can read {INBOX}. Saved in Credential Manager."
    assert read_file(home) == f"# mine\nINBOX_REPO={INBOX}\n" and credential.load() == canary
    assert github.calls == [("GET", INBOX_PATH, canary, None), ("GET", ISSUES_PATH, canary, None)]  # the Settings check
    assert text_of(page, "phoneKeyStatus") == "A laptop key is saved on this laptop."
    assert saved == [{"INBOX_REPO": INBOX}] and screen.inboxEdit.text() == INBOX and not screen.has_changes()
    assert page.phoneKey.text() == "" and page.phoneKeyCheck.isEnabled()


def test_phone_panel_the_check_runs_off_the_window_thread_and_keeps_the_window_free(make, qtbot, github, canary):
    screen = make("")
    page = phone(screen)
    github.block = threading.Event()
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    assert github.entered.wait(5)
    assert text_of(page, "phoneKeyResult") == "Checking…" and not page.phoneKeyCheck.isEnabled()
    qtbot.wait(50)  # the window still runs while GitHub holds its answer
    assert threading.get_ident() not in github.thread_ids
    github.block.set()
    settle(qtbot, screen)
    assert page.phoneKeyCheck.isEnabled()


UNUSABLE = "GitHub did not give an answer this can use. Try again."


@pytest.mark.parametrize("path, answer, words", [
    (INBOX_PATH, response(401, {"message": "Bad credentials"}), "The key was refused"),
    (INBOX_PATH, response(403, {"message": "Resource not accessible"}), f"The key can't see {INBOX}"),
    (INBOX_PATH, response(404, NOT_FOUND), f"The key can't see {INBOX}"),
    (INBOX_PATH, net.NetError("The connection to the server failed."), "No internet connection"),
    (INBOX_PATH, response(500), UNUSABLE),
    (INBOX_PATH, response(200, {"private": False}), "The inbox must be a private repository"),
    (INBOX_PATH, response(200, {}), "The inbox must be a private repository"),
    (ISSUES_PATH, response(403, {"message": "metadata only"}), f"The key can't read the issues of {INBOX}"),
    (ISSUES_PATH, response(401, {"message": "Bad credentials"}), "The key was refused"),
    (ISSUES_PATH, net.NetError("The connection to the server failed."), "No internet connection"),
])
def test_phone_panel_saves_nothing_when_the_check_fails(make, qtbot, home, github, canary, saved, path, answer, words):
    credential.delete()
    screen = make("# mine\n")
    page = phone(screen)
    github.routes[("GET", path)] = answer
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    assert text_of(page, "phoneKeyResult") == words
    assert read_file(home) == "# mine\n" and credential.load() is None and saved == []
    assert page.phoneKey.text() == "" and text_of(page, "phoneKeyStatus") == "No laptop key saved yet."
    assert screen.inboxEdit.text() == "" and canary not in " ".join(every_text(screen))


def test_a_failed_check_keeps_the_inbox_and_key_that_were_saved_before(make, qtbot, home, github, canary):
    credential.save(canary)
    screen = make("INBOX_REPO=old/name\n")
    page = phone(screen)
    github.routes[("GET", INBOX_PATH)] = response(401, {"message": "Bad credentials"})
    page.phoneInbox.setText(INBOX)
    type_key(page, canary[::-1])
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    assert credential.load() == canary and read_file(home) == "INBOX_REPO=old/name\n"
    assert screen.inboxEdit.text() == "old/name"


def test_a_new_inbox_and_key_replace_the_old_ones_together_after_a_good_check(make, qtbot, home, github, canary):
    credential.save(canary)
    screen = make("INBOX_REPO=old/name\n")
    page = phone(screen)
    page.phoneInbox.setText(INBOX)
    type_key(page, canary[::-1])
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    assert credential.load() == canary[::-1] and read_file(home) == f"INBOX_REPO={INBOX}\n"
    assert screen.saved_settings().inbox_repo == INBOX


def test_the_same_inbox_saves_only_the_key(make, qtbot, home, github, canary, saved):
    screen = make(f"INBOX_REPO={INBOX}\n")
    before = file_stamp(home)
    page = phone(screen)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    assert credential.load() == canary and file_stamp(home) == before and saved == []


def test_the_inbox_is_put_back_when_the_key_cannot_be_stored(make, qtbot, home, github, canary, saved, monkeypatch):
    screen = make("INBOX_REPO=old/name\n")
    page = phone(screen)

    def broken(secret):
        raise credential.CredentialError(credential.SAVE_FAILED)

    monkeypatch.setattr(credential, "save", broken)
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    assert text_of(page, "phoneKeyResult") == "The key could not be saved on this laptop."
    assert read_file(home) == "INBOX_REPO=old/name\n" and saved == [] and screen.saved_settings().inbox_repo == "old/name"
    assert canary not in " ".join(every_text(screen))


def test_the_settings_file_that_cannot_be_written_keeps_the_key_out_too(make, qtbot, home, github, canary, monkeypatch):
    screen = make("")
    page = phone(screen)

    def broken(*args, **kwargs):
        raise SettingsError("settings.env could not be written")

    monkeypatch.setattr("transcript_shelf.settings_screen.write_values", broken)
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    assert credential.load() is None
    assert text_of(page, "phoneKeyResult") == "The settings file could not be written, so nothing was saved."


@pytest.mark.parametrize("inbox, key, words", [
    ("", "k", "Type the inbox name (owner/name) first."),
    ("justaname", "k", "Type the inbox name (owner/name) first."),
    ("a/b/c", "k", "Type the inbox name (owner/name) first."),
    (INBOX, "", "Paste the laptop key first."),
    (INBOX, "   ", "Paste the laptop key first."),
    (INBOX, "has a space", "That does not look like a GitHub key."),
    (INBOX, "x" * 300, "That does not look like a GitHub key."),
])
def test_missing_or_badly_shaped_input_sends_nothing_and_still_clears_the_key_field(make, github, canary, inbox, key, words):
    screen = make("")
    page = phone(screen)
    page.phoneInbox.setText(inbox)
    type_key(page, canary if key == "k" else key)
    page.phoneKeyCheck.click()
    assert page.phoneKey.text() == "" and github.calls == [] and text_of(page, "phoneKeyResult") == words


def test_a_key_with_spaces_from_a_paste_is_trimmed(make, qtbot, github, canary):
    screen = make("")
    page = phone(screen)
    page.phoneInbox.setText(INBOX)
    type_key(page, f"  {canary}\t")
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    assert github.calls[0][2] == canary and credential.load() == canary


def test_pressing_check_and_save_twice_is_one_check(make, qtbot, github, canary):
    screen = make("")
    page = phone(screen)
    github.block = threading.Event()
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    assert github.entered.wait(5)
    type_key(page, canary)
    page.phoneKeyCheck.click()  # the second press while one is out
    github.block.set()
    settle(qtbot, screen)
    assert len(github.calls) == 2  # one check: the inbox, then its issues


def test_the_inbox_changed_during_the_check_means_the_key_is_not_kept(make, qtbot, home, github, canary):
    screen = make("")
    page = phone(screen)
    github.block = threading.Event()
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    assert github.entered.wait(5)
    page.phoneInbox.setText("someone/elsewhere")
    github.block.set()
    settle(qtbot, screen)
    assert credential.load() is None and read_file(home) == ""
    assert text_of(page, "phoneKeyResult") == ("The inbox name changed while the key was checked, so the key was not kept. "
                                               "Check it again.")


def test_a_check_still_out_when_settings_closes_stores_nothing(make, qtbot, bg, home, github, canary):
    screen = make("")
    page = phone(screen)
    github.block = threading.Event()
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    assert github.entered.wait(5)
    screen.close()
    github.block.set()
    assert bg.submit(lambda: None).wait(5)  # one job at a time, in order: the held check has finished by now
    assert credential.load() is None and read_file(home) == ""


def test_a_saved_key_shows_the_saved_line_with_the_field_empty_and_none_shows_the_other(make, canary):
    credential.delete()
    assert text_of(phone(make("")), "phoneKeyStatus") == "No laptop key saved yet."
    credential.save(canary)
    page = phone(make(""))
    assert text_of(page, "phoneKeyStatus") == "A laptop key is saved on this laptop." and page.phoneKey.text() == ""
    assert canary not in " ".join(every_text(page))


def test_a_key_saved_in_the_settings_group_between_visits_is_known_when_the_page_is_shown_again(make, link, canary):
    credential.delete()
    screen = make(f"INBOX_REPO={INBOX}\n")
    page = phone(screen)
    assert text_of(page, "phoneKeyStatus") == "No laptop key saved yet." and not page.phoneCheckNow.isEnabled()
    page.backButton.click()
    credential.save(canary)  # Settings' own Replace key… saved it
    page = phone(screen)
    assert text_of(page, "phoneKeyStatus") == "A laptop key is saved on this laptop." and page.phoneCheckNow.isEnabled()


def test_the_inbox_field_starts_from_the_saved_name(make):
    assert phone(make(f"INBOX_REPO={INBOX}\n")).phoneInbox.text() == INBOX


# ---- Phone setup: step 3's copy box and the copy button ---------------------------------------------------------------

def test_step_three_shows_the_saved_inbox_name_and_copies_it(make):
    screen = make(f"INBOX_REPO={INBOX}\n")
    page = phone(screen)
    assert text_of(page, "phoneInboxName") == INBOX
    click(page, "phoneCopy3")
    assert QGuiApplication.clipboard().text() == INBOX and text_of(page, "phoneReply") == f"› Inbox name copied: {INBOX}"


def test_step_three_without_a_saved_inbox_says_to_save_the_name_above_first(make):
    page = phone(make(""))
    assert text_of(page, "phoneInboxName") == "Save the inbox name above first."
    assert not child(page, QPushButton, "phoneCopy3").isEnabled()


def test_the_copy_button_of_the_this_laptop_block_copies_what_is_typed(make):
    page = phone(make(""))
    page.phoneInbox.setText("")
    assert not page.phoneInboxCopy.isEnabled()
    page.phoneInbox.setText(INBOX)
    page.phoneInboxCopy.click()
    assert QGuiApplication.clipboard().text() == INBOX and text_of(page, "phoneReply") == f"› Inbox name copied: {INBOX}"


def test_step_three_shows_the_new_name_once_the_key_check_saved_it(make, qtbot, github, canary):
    screen = make("")
    page = phone(screen)
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    assert text_of(page, "phoneInboxName") == INBOX and child(page, QPushButton, "phoneCopy3").isEnabled()


# ---- the guide buttons ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("button, section", [
    ("phoneGuide1", "making-the-phone-key"), ("phoneGuide2", "installing-http-shortcuts"),
])
def test_the_guide_buttons_open_the_guide_at_their_section(make, link, button, section):
    page = phone(make(""))
    click(page, button)
    assert link.opened == [f"{GUIDE}#{section}"]


def test_get_the_shortcut_opens_the_guide_section_now_the_repository_is_public(make, link):
    assert phone_screen.REPO_IS_PUBLIC is True  # the shipped value: the repository went public on 2026-12-07
    page = phone(make(""))
    click(page, "phoneGuide3")
    assert link.opened == [f"{GUIDE}#importing-the-shortcut"]
    assert "Send this file to the phone yourself" not in text_of(page, "phoneText3")


def test_while_the_repository_is_private_get_the_shortcut_shows_the_file_and_the_step_says_to_send_it(make, link, monkeypatch):
    monkeypatch.setattr(phone_screen, "REPO_IS_PUBLIC", False)  # the private state, which the shipped value no longer is
    page = phone(make(""))
    assert phone_screen.REPO_IS_PUBLIC is False
    assert text_of(page, "phoneText3").endswith("Send this file to the phone yourself (for example by email), then open it "
                                                "with HTTP Shortcuts.")
    click(page, "phoneGuide3")
    shortcut = resources.path("phone/send-to-transcript-shelf.json")
    assert link.opened == [shortcut.parent] and shortcut.is_file()  # the folder that holds the file
    assert text_of(page, "phoneReply") == "› The shortcut file is in the folder that opened: send-to-transcript-shelf.json"


def test_the_renew_guide_button_opens_the_renewing_keys_section(make, link):
    page = renew(make(""))
    click(page, "renewGuide1")
    assert link.opened == [f"{GUIDE}#renewing-keys"]


@pytest.mark.parametrize("section", ["", "x", "making-the-phone-key#", "../x", "renewing-keys\n", "RENEWING-KEYS"])
def test_only_the_four_known_sections_are_ever_opened(make, link, section):
    page = phone(make(""))
    with pytest.raises(ValueError):
        page.open_guide(section)
    assert link.opened == []


def test_the_help_line_names_the_variable_that_receives_the_share_in_the_shortcut_file():
    """The words name the variable the file really marks as the share's receiver (not the one the script sets), and the box
    that puts the button in the Share menu."""
    import json
    data = json.loads(resources.path(phone_screen.SHORTCUT_FILE).read_text(encoding="utf-8"))
    receivers = [v["key"] for v in data["variables"] if v.get("isShareText")]
    others = [v["key"] for v in data["variables"] if not v.get("isShareText")]
    assert len(receivers) == 1 and receivers[0] == "shared_text" and "link" in others  # the file as it is
    words = phone_screen._HELP[0][1]
    assert receivers[0] in words
    for other in others:
        assert other not in words.replace("shared_text", "")  # no other variable is named as the one to tick
    assert data["categories"][0]["shortcuts"][0]["launcherShortcut"] is True
    assert "Show as app shortcut on launcher" in words


def test_the_guide_address_is_the_phone_guide_and_follows_the_repository_the_release_check_uses():
    assert phone_screen.GUIDE_ADDRESS == GUIDE and GUIDE.endswith("/docs/PHONE.md")


def test_the_guide_address_follows_the_repository_the_release_check_uses():
    assert f"/repos/{GUIDE.split('/')[3]}/{GUIDE.split('/')[4]}/" in net.RELEASES_PATH


@pytest.mark.parametrize("error", [OSError("no app"), ValueError("not one the tool opens")])
def test_a_guide_that_cannot_be_opened_says_so(make, link, error):
    page = phone(make(""))
    link.open_error = error
    click(page, "phoneGuide1")
    assert text_of(page, "phoneReply") == "› The guide could not be opened."


# ---- the fixed addresses the guides and the update link open --------------------------------------------------------------

UPDATE_PAGE = "https://transcript-shelf.arielmaningas.com/download/"
# The four buttons of Phone setup and Renew keys, in the order they are pressed below, then the shortcut's import link (behind
# REPO_IS_PUBLIC, which the test turns on) and, last, the update link. Written out here, not built from the module's own names.
GUIDE_PRESSED = [
    f"{GUIDE}#making-the-phone-key",
    f"{GUIDE}#installing-http-shortcuts",
    f"{GUIDE}#importing-the-shortcut",  # Get the shortcut, once the repository is public
    f"{GUIDE}#renewing-keys",
]


def test_the_guide_and_update_links_are_the_pages_fixed_https_addresses():
    from urllib.parse import urlsplit
    assert settings_screen.DOWNLOAD_ADDRESS == UPDATE_PAGE
    assert phone_screen.GUIDE_ADDRESS == GUIDE
    assert phone_screen.GUIDE_SECTIONS == ("making-the-phone-key", "installing-http-shortcuts", "importing-the-shortcut",
                                           "renewing-keys", "making-the-inbox", "making-the-laptop-key")
    guides = [phone_screen.guide_address(section) for section in phone_screen.GUIDE_SECTIONS]
    assert guides == [f"{GUIDE}#{s}" for s in ("making-the-phone-key", "installing-http-shortcuts", "importing-the-shortcut",
                                                "renewing-keys", "making-the-inbox",
                                                "making-the-laptop-key")]
    for address in [*guides, UPDATE_PAGE]:
        parts = urlsplit(address)
        assert parts.scheme == "https" and parts.query == "" and parts.username is None and parts.password is None
        assert parts.port is None and parts.hostname == parts.netloc  # no user part, no port
        assert address.isascii() and address == address.strip() and " " not in address
    assert {urlsplit(a).netloc for a in guides} == {"github.com"}
    assert {urlsplit(a).path for a in guides} == {"/sumguywhowantstobuild/transcript-shelf/blob/main/docs/PHONE.md"}
    update = urlsplit(UPDATE_PAGE)
    assert (update.netloc, update.path, update.fragment) == ("transcript-shelf.arielmaningas.com", "/download/", "")
    assert phone_screen.REPO_IS_PUBLIC is True  # the repository is public, so the shortcut's import link is the guide's section


def test_only_the_fixed_addresses_are_handed_to_the_opener_in_the_source():
    """Every call that hands something to the window's opener from these two screens, read from the source: the update link is
    the module's constant, and the guide buttons give a ``guide_address`` of a fixed section or the shortcut's folder."""
    import re
    root = Path(settings_screen.__file__).parent
    settings_source = (root / "settings_screen.py").read_text(encoding="utf-8")
    assert re.findall(r"\.open_outside\(([^)]*)\)", settings_source) == ["DOWNLOAD_ADDRESS"]
    phone_source = (root / "phone_screen.py").read_text(encoding="utf-8")
    assert re.findall(r"\.open_outside\(([^)]*)\)", phone_source) == ["target"]  # the one wrapper, ``_open``
    assert re.findall(r"self\._open\(([^\n]*)\)", phone_source) == ['guide_address(section)', "shortcut.parent",
                                                                     'guide_address("renewing-keys")']
    assert re.findall(r"self\.open_guide\(([^\n]*)\)", phone_source) == ['self.sender().property("section")',
                                                                         '"importing-the-shortcut"']


def answered(tag_and_more):
    return {("GET", net.RELEASES_PATH): response(200, tag_and_more)}


NEWER = {"tag_name": "v9.9.9"}
# Release answers that carry an address or odd text in their fields: only the made-up ``MU-`` values are ever used.
ODD_NEWER = {"tag_name": "v9.9.9", "name": "MU-name https://evil.invalid/MU-name", "html_url": "https://evil.invalid/MU-release",
             "body": "Download from https://evil.invalid/MU-body", "assets": [{"browser_download_url": "https://evil.invalid/MU-a"}]}
ODD_TAGS = ["https://evil.invalid/MU-tag", "v9.9.9/../MU", "v9.9.9\nhttps://evil.invalid/MU", "javascript:MU", "v9.9.9?MU=1",
            "..\\..\\MU", "", None, 9, ["v9.9.9"]]


def press_every_guide_and_the_update_control(make, qtbot, link, github, text=""):
    """Drive the real screens: the four guide buttons (the shortcut's import link on, as after the go-public), then the version
    check and, when it is shown, the update control. Returns what the opener got, in order."""
    screen = make(text, github=github)
    page = phone(screen)
    for name in ("phoneGuide1", "phoneGuide2", "phoneGuide3"):
        click(page, name)
    page.backButton.click()
    page = renew(screen)
    click(page, "renewGuide1")
    page.backButton.click()
    screen.versionCheck.click()
    settle(qtbot, screen)
    if screen.versionDownload.isVisible():
        screen.versionDownload.click()
    return list(link.opened)


def test_the_opener_gets_only_those_fixed_addresses(make, qtbot, link, monkeypatch):
    monkeypatch.setattr(phone_screen, "REPO_IS_PUBLIC", True)
    # a newer version: the four guides, then the download page
    github = FakeGitHub(answered(ODD_NEWER))
    assert press_every_guide_and_the_update_control(make, qtbot, link, github) == [*GUIDE_PRESSED, UPDATE_PAGE]
    # settings that hold other addresses and names change nothing
    link.opened.clear()
    text = "INBOX_REPO=MU-owner/MU-inbox\nTRANSCRIPTS_REMOTE=https://evil.invalid/MU.git\nTHEME=Light\n"
    assert press_every_guide_and_the_update_control(make, qtbot, link, FakeGitHub(answered(NEWER)), text) == [
        *GUIDE_PRESSED, UPDATE_PAGE]
    # a tag that is not a version, in any shape: no update control at all, the guides unchanged
    for tag in ODD_TAGS:
        link.opened.clear()
        got = press_every_guide_and_the_update_control(make, qtbot, link, FakeGitHub(answered({"tag_name": tag})))
        assert got == GUIDE_PRESSED, tag
    for other in ({"tag_name": "v0.2.0"}, {"tag_name": "v0.1.0"}, "not a release", ["v9.9.9"], None):
        link.opened.clear()
        got = press_every_guide_and_the_update_control(make, qtbot, link, FakeGitHub(answered(other)))
        assert got == GUIDE_PRESSED, other


@pytest.mark.parametrize("sneak", [
    lambda screen: f"{settings_screen.DOWNLOAD_ADDRESS}{screen.versionResult.text().split(': ')[1].rstrip('.')}",  # the tag in it
    lambda screen: screen.versionResult.text(),  # the shown words as the address
])
def test_the_fixed_address_test_fires_when_the_tag_is_put_into_the_link(make, qtbot, link, monkeypatch, sneak):
    """The check above is not vacuous: with the update control planted to open an address built from the tag, the list it
    compares is no longer the fixed one."""
    monkeypatch.setattr(phone_screen, "REPO_IS_PUBLIC", True)

    def planted(self):
        self._page_link().open_outside(sneak(self))

    monkeypatch.setattr(SettingsScreen, "_open_download_page", planted)
    got = press_every_guide_and_the_update_control(make, qtbot, link, FakeGitHub(answered(NEWER)))
    assert len(got) == 5 and got != [*GUIDE_PRESSED, UPDATE_PAGE] and "v9.9.9" in got[-1]


def test_the_download_page_control_opens_the_page_and_says_so_when_it_cannot(make, qtbot, link):
    screen = make("", github=FakeGitHub(answered(NEWER)))
    screen.versionCheck.click()
    settle(qtbot, screen)
    assert text_of(screen, "versionResult") == "A newer version is out: v9.9.9." and screen.versionDownload.isVisible()
    assert not screen.versionOpenResult.isVisible()
    screen.versionDownload.click()
    assert link.opened == [UPDATE_PAGE] and not screen.versionOpenResult.isVisible()
    for error in (OSError("no app"), ValueError("not one the tool opens")):
        link.open_error = error
        screen.versionDownload.click()
        assert text_of(screen, "versionOpenResult") == "The download page could not be opened." and screen.versionOpenResult.isVisible()
        assert text_of(screen, "versionResult") == "A newer version is out: v9.9.9."  # the answer is still said
        link.open_error = None
        screen.versionCheck.click()  # the next check clears the message
        assert not screen.versionOpenResult.isVisible()
        settle(qtbot, screen)
    assert link.opened == [UPDATE_PAGE]


def test_a_later_successful_open_takes_the_could_not_be_opened_line_away(make, qtbot, link):
    screen = make("", github=FakeGitHub(answered(NEWER)))
    screen.versionCheck.click()
    settle(qtbot, screen)
    link.open_error = OSError("no app")
    screen.versionDownload.click()
    assert screen.versionOpenResult.isVisible() and link.opened == []
    link.open_error = None
    screen.versionDownload.click()
    assert link.opened == [UPDATE_PAGE] and not screen.versionOpenResult.isVisible()  # it opened: no complaint stays


def test_the_real_opener_path_accepts_the_fixed_addresses_and_hands_them_to_the_helper(make, qtbot, link, monkeypatch):
    """The window gives the screens ``proc.open_outside``, which asks ``opener.allowed`` and starts the helper that calls the
    shell. Here the screens' link is that real function, with only the two calls that would start a program replaced by
    recorders: the download page and the four guide sections are accepted and reach the helper's own shell call."""
    started, shell = [], []
    monkeypatch.setattr(proc, "start_outside", started.append)
    monkeypatch.setattr(opener, "_shell_open", lambda target: shell.append(target) or True)
    monkeypatch.setattr(phone_screen, "REPO_IS_PUBLIC", True)
    for address in [UPDATE_PAGE, *GUIDE_PRESSED]:
        assert opener.allowed(address) is True, address
    link.open_outside = proc.open_outside  # what ``MainWindow`` passes on (``app.py``: ``open_outside=open_outside``)
    assert press_every_guide_and_the_update_control(make, qtbot, link, FakeGitHub(answered(NEWER))) == []  # (nothing recorded by the fake)
    assert [cmd[-1] for cmd in started] == [*GUIDE_PRESSED, UPDATE_PAGE]
    assert all(cmd[-2] == "--" for cmd in started)
    for cmd in started:  # the helper, given what was started
        assert opener.main(cmd[-2:]) == 0
    assert shell == [*GUIDE_PRESSED, UPDATE_PAGE]


def test_with_no_window_behind_the_screen_the_download_control_opens_nothing(qtbot, tmp_path, home, bg, monkeypatch):
    """A screen with no window behind it (its link never attached) does nothing when the control is pressed: no helper is
    started and no shell call is made (both recorded), and no complaint is shown."""
    started, shell = [], []
    monkeypatch.setattr(proc, "start_outside", started.append)
    monkeypatch.setattr(opener, "_shell_open", lambda target: shell.append(target) or True)
    monkeypatch.setattr(os, "startfile", lambda *a, **k: shell.append(a), raising=False)
    write_file(home, "")
    settings = load_settings(home, {"USERPROFILE": str(tmp_path / "profile")})
    screen = SettingsScreen(home, settings, submit=bg.submit, github=FakeGitHub(answered(NEWER)),
                            git=lambda *a, **k: Result(128, "", ""), which=lambda name: None, today=lambda: TODAY,
                            ask_unsaved=lambda parent: "cancel", ask_replace=lambda parent: False,
                            choose_folder=lambda parent, start: "", poll_ms=10, on_saved=lambda changes: None)
    qtbot.addWidget(screen)
    screen.show()
    screen.versionCheck.click()
    settle(qtbot, screen)
    assert text_of(screen, "versionResult") == "A newer version is out: v9.9.9." and screen.versionDownload.isVisible()
    screen.versionDownload.click()
    assert not screen.versionOpenResult.isVisible()
    assert started == [] and shell == []


# ---- step 6 and Check now ---------------------------------------------------------------------------------------------

def route(link, home, canary, inbox=INBOX, key=True):
    write_file(home, f"INBOX_REPO={inbox}\n" if inbox else "")
    if key:
        credential.save(canary)
    else:
        credential.delete()


# ---- the first box, a saved key, five counted steps --------------------------------------------------------------------

def test_this_laptop_links_the_guide_for_the_inbox_and_the_laptop_key(make, link, home, canary):
    route(link, home, canary, "", key=False)
    page = phone(make(None))
    assert text_of(page, "phoneLaptopIntro") == ("First make a private, empty repository on GitHub for your inbox, then a key "
                                                 "that can read it.")
    assert child(page, QPushButton, "phoneLaptopGuide").text() == "How to make these"
    assert child(page, QWidget, "phoneLaptopIntro").isVisibleTo(page)  # shown while no key is saved
    assert child(page, QPushButton, "phoneLaptopGuide").isVisibleTo(page)
    click(page, "phoneLaptopGuide")
    assert link.opened == [f"{GUIDE}#making-the-inbox"]
    route(link, home, canary, INBOX, key=True)  # once a key is saved the line and its link go
    page = phone(make(None))
    assert not child(page, QWidget, "phoneLaptopIntro").isVisibleTo(page)
    assert not child(page, QPushButton, "phoneLaptopGuide").isVisibleTo(page)


def test_a_saved_key_shows_dots_and_the_replace_words_and_the_field_stays_empty(make, link, home, canary):
    route(link, home, canary, INBOX, key=True)
    page = phone(make(None))
    assert page.phoneKey.text() == ""  # the dots are the placeholder only: Check and save can never send them
    assert page.phoneKey.placeholderText() == "•••••••••••• Saved. Paste a new key only to replace it."
    route(link, home, canary, INBOX, key=False)
    page = phone(make(None))
    assert page.phoneKey.placeholderText() == "Paste the key you made for this laptop"


def test_the_page_is_done_at_five_of_five_and_step_six_is_marked_optional(make, link, home, canary):
    route(link, home, canary, INBOX, key=True)
    page = phone(make(None))
    assert text_of(page, "phoneOptional6") == "OPTIONAL"
    assert not child(page, QWidget, "phoneDoneLine").isVisibleTo(page)
    assert not child(page, QWidget, "phoneDoneTick").isVisibleTo(page)
    assert text_of(page, "phoneProgress") == "0 of 5 done · about 10 minutes, Android"
    page.phoneExpiry.setText("2027-12-09")  # step 4 is ticked with the date the keys expire
    for number in range(1, 6):
        click(page, f"phoneDone{number}")
    assert text_of(page, "phoneProgress") == "5 of 5 done"  # nothing left to take ten minutes (drawing 18)
    assert text_of(page, "phoneDoneLine") == "Phone setup is done. Share a post any time; it arrives here."
    assert child(page, QWidget, "phoneDoneLine").isVisibleTo(page)
    assert child(page, QLabel, "phoneDoneLine").property("kind") == "ok"
    assert child(page, QWidget, "phoneDoneTick").isVisibleTo(page)  # the green tick in front of the done line
    assert not page.step_done(6)  # the arrival check stays, on its own, as an optional confirm


def _place(page, name):
    widget = child(page, QWidget, name)
    return widget.geometry().translated(widget.mapTo(page, QPoint(0, 0)) - widget.pos())


def test_the_optional_tag_is_a_chip_on_step_sixs_title_line(make, link, home, canary):
    """Drawing 16 to 18: OPTIONAL sits after HERE on the title's own line, as a small bordered tag, not on a line of its own."""
    route(link, home, canary, INBOX, key=True)
    page = phone(make(None))
    QApplication.processEvents()
    chip, where = child(page, QLabel, "phoneOptional6"), child(page, QLabel, "phoneWhere6")
    assert chip.property("role") == "optionalTag" and chip.isVisibleTo(page)
    assert chip.parentWidget() is where.parentWidget()  # one flowing line: the title, HERE, OPTIONAL
    chip_at, where_at, words_at = _place(page, "phoneOptional6"), _place(page, "phoneWhere6"), _place(page, "phoneText6")
    assert chip_at.left() > where_at.right() and abs(chip_at.center().y() - where_at.center().y()) <= 3
    assert words_at.top() >= chip_at.bottom()  # the step's words start under that line
    assert [w.objectName() for w in page.findChildren(QLabel) if w.objectName().startswith("phoneOptional")] == [
        "phoneOptional6"]  # only step 6 is optional


def test_the_guide_link_follows_the_intro_on_its_line_and_a_saved_key_is_said_in_green(make, link, home, canary):
    route(link, home, canary, "", key=False)
    page = phone(make(None))
    QApplication.processEvents()
    intro, guide = _place(page, "phoneLaptopIntro"), _place(page, "phoneLaptopGuide")
    assert guide.left() > intro.right() and abs(guide.center().y() - intro.center().y()) <= 4  # drawing 16
    assert child(page, QLabel, "phoneKeyStatus").property("kind") in ("", None)
    inbox_at = _place(page, "phoneInbox")
    route(link, home, canary, INBOX, key=True)
    page = phone(make(None))
    QApplication.processEvents()
    assert child(page, QLabel, "phoneKeyStatus").property("kind") == "ok"  # drawing 17: the saved line in green
    intro = child(page, QWidget, "phoneLaptopIntro")
    assert not intro.isVisibleTo(page)
    # their line goes with them (an empty row would keep the box's spacing above and below it), so the inbox box moves up
    assert not intro.parentWidget().isVisibleTo(page) and intro.parentWidget() is not page.phoneInbox.parentWidget()
    assert _place(page, "phoneInbox").top() < inbox_at.top()


def test_five_of_five_without_the_inbox_or_key_says_shares_cant_arrive(make, link, home, canary):
    route(link, home, canary, "", key=False)
    page = phone(make(None))
    page.phoneExpiry.setText("2027-12-09")
    for number in range(1, 6):
        click(page, f"phoneDone{number}")
    assert text_of(page, "phoneDoneLine") == ("The steps are ticked, but the inbox name and laptop key below aren't saved "
                                              "yet, so shares can't arrive.")
    assert not child(page, QWidget, "phoneDoneTick").isVisibleTo(page)  # no tick: it isn't done until shares can arrive
    assert child(page, QLabel, "phoneDoneLine").property("kind") in ("", None)


def test_step_two_names_http_request_shortcuts(make):
    page = phone(make(""))
    assert text_of(page, "phoneTitle2") == "Install HTTP Request Shortcuts"
    assert "On Google Play it's called HTTP Request Shortcuts" in text_of(page, "phoneText2")


@pytest.mark.parametrize("inbox, key", [("", False), (INBOX, False), ("", True)])
def test_check_now_is_off_without_an_inbox_and_a_key(make, link, home, canary, inbox, key):
    route(link, home, canary, inbox, key)
    page = phone(make(None))
    assert not child(page, QPushButton, "phoneCheckNow").isEnabled()
    assert text_of(page, "phoneStatus") == "Save the inbox name and laptop key above first."
    assert link.checks == 0


def test_check_now_comes_on_once_the_inbox_and_key_are_saved_here(make, qtbot, link, home, github, canary):
    route(link, home, canary, "", False)
    screen = make(None)
    page = phone(screen)
    assert not child(page, QPushButton, "phoneCheckNow").isEnabled()
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    assert child(page, QPushButton, "phoneCheckNow").isEnabled()
    assert text_of(page, "phoneStatus") == "Waiting for your first share. Next check in 4 minutes."


@pytest.mark.parametrize("seconds, words", [
    (240.0, "Next check in 4 minutes."), (241.0, "Next check in 5 minutes."), (60.0, "Next check in 1 minute."),
    (59.0, "Next check in 1 minute."), (1.0, "Next check in 1 minute."), (0.0, "Next check in 1 minute."),
    (300.0, "Next check in 5 minutes."),
])
def test_the_countdown_is_whole_minutes_rounded_up_and_never_under_one(make, qtbot, link, home, canary, seconds, words):
    route(link, home, canary)
    link.seconds = seconds
    page = phone(make(None))
    assert text_of(page, "phoneStatus") == f"Waiting for your first share. {words}"


def test_no_countdown_is_shown_when_the_window_cannot_say(make, link, home, canary):
    route(link, home, canary)
    link.seconds = None
    assert text_of(phone(make(None)), "phoneStatus") == "Waiting for your first share."


def test_the_countdown_follows_the_window_as_it_changes(make, qtbot, link, home, canary):
    route(link, home, canary)
    page = phone(make(None))
    link.seconds = 120.0
    wait_for(qtbot, lambda: text_of(page, "phoneStatus").endswith("Next check in 2 minutes."))


def test_after_a_share_is_marked_done_and_before_it_arrives_the_status_says_so(make, link, home, canary):
    route(link, home, canary)
    page = phone(make(None))
    click(page, "phoneDone5")
    assert text_of(page, "phoneStatus") == "Not checked since your share. Next check in 4 minutes."


def test_step_six_ticks_itself_when_a_share_has_arrived_and_says_so(make, qtbot, link, home, canary):
    route(link, home, canary)
    page = phone(make(None))
    assert not page.step_done(6)
    link.receipts = [100.0]
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == "1 picked up from your phone. The phone route works.")
    assert page.step_done(6)
    assert text_of(page, "phoneProgress") == "0 of 5 done · about 10 minutes, Android"  # step 6 is optional, not counted
    assert text_of(page, "phoneReply") == "› Picked up 1 from your phone. It is in the line now."
    link.receipts = [100.0, 200.0, 300.0]
    wait_for(qtbot, lambda: text_of(page, "phoneStatus").startswith("3 picked up"))
    assert text_of(page, "phoneReply") == "› Picked up 2 from your phone. It is in the line now."
    assert link.meta == {}  # step 6 is never stored


def test_clicking_the_mark_of_step_six_says_it_ticks_itself(make, qtbot):
    page = phone(make(""))
    qtbot.mouseClick(child(page, QWidget, "phoneMark6"), Qt.MouseButton.LeftButton)
    assert text_of(page, "phoneReply") == "› This step ticks itself when a share arrives."
    assert not page.step_done(6)


def test_check_now_calls_the_window_and_says_so(make, link, home, canary):
    route(link, home, canary)
    page = phone(make(None))
    click(page, "phoneCheckNow")
    assert link.checks == 1 and text_of(page, "phoneReply") == "› Checking the phone inbox now."


def test_while_a_check_is_out_the_status_says_checking(make, qtbot, link, home, canary):
    route(link, home, canary)
    page = phone(make(None))
    link.checking = True
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == "Checking…")
    link.checking = False
    wait_for(qtbot, lambda: text_of(page, "phoneStatus").startswith("Waiting for your first share"))


def test_a_failed_check_shows_the_boards_phone_notice_words(make, qtbot, link, home, canary):
    route(link, home, canary)
    page = phone(make(None))
    link.problem = "Phone inbox: the laptop key was refused. Make a new one (phone guide, renewing keys)."
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == link.problem)
    assert child(page, QLabel, "phoneStatus").property("kind") == "bad"
    link.problem = ""
    wait_for(qtbot, lambda: text_of(page, "phoneStatus").startswith("Waiting for your first share"))


# ---- the page through the real window, line file and inbox checks -----------------------------------------------------

class Rig:
    """A window over a real line file and the real inbox checks (run on the one background thread) over a fake inbox, with
    the real Settings screen opened by the gear."""

    def __init__(self, qtbot, tmp_path, home, bg, github, canary, clock, wall, issues=()):
        self.store = LineStore(tmp_path / "line.db")
        write_file(home, f"INBOX_REPO={INBOX}\nKEYS_EXPIRE_ON=2026-12-02\n")
        credential.save(canary)
        self.home = home
        self.settings = load_settings(home, {"USERPROFILE": str(tmp_path / "profile")})
        self.inbox_github = FakeInbox(issues)
        self.inbox = InboxChecks(self.store, lambda: self.settings, submit=bg.submit, github=self.inbox_github)
        self.opened: list = []
        self.screens: list[SettingsScreen] = []
        self.saved: list = []

        def apply_saved(changes):
            self.saved.append(changes)
            self.settings = load_settings(home, {"USERPROFILE": str(tmp_path / "profile")})

        def factory():
            screen = SettingsScreen(home, load_settings(home, {"USERPROFILE": str(tmp_path / "profile")}),
                                    submit=bg.submit, github=github, git=lambda *a, **k: Result(128, "", ""),
                                    which=lambda name: None, today=lambda: TODAY, poll_ms=10, on_saved=apply_saved)
            self.screens.append(screen)
            return screen

        self.window = MainWindow(self.store, ProgressBox(), [], False, self.opened.append, home, tmp_path / "t",
                                 clock=clock, wall=wall, poll_ms=20, inbox=self.inbox, settings_now=lambda: self.settings,
                                 settings_screen=factory)
        qtbot.addWidget(self.window)
        self.window.resize(1040, 760)
        self.window.show()

    def close(self):
        self.store.close()


@pytest.fixture
def rig_for(qtbot, tmp_path, home, bg, github, canary, clock, wall):
    made = []

    def build(issues=()):
        found = Rig(qtbot, tmp_path, home, bg, github, canary, clock, wall, list(issues))
        made.append(found)
        return found

    yield build
    for each in made:
        each.close()


@pytest.fixture
def rig(rig_for):
    return rig_for([issue(101, 1, LINK_A)])


@pytest.fixture
def quiet(rig_for):
    """The same, with an empty inbox: the first check finds nothing."""
    return rig_for([])


@pytest.fixture
def clock():
    return Clock(1000.0)


@pytest.fixture
def wall():
    return Clock(time.time())  # the line stamps a receipt with the real clock, so the window's wall clock starts there


def time_of(year, month, day, hour=12) -> float:
    return time.mktime((year, month, day, hour, 0, 0, 0, 0, -1))


def test_phone_panel_ticks_on_first_share(quiet, qtbot):
    """Opened through the gear and Settings with nothing in the inbox: the page waits. A share is made on the phone; Check
    now collects it (a real receipt in the real line file); the last step ticks itself, and is never stored."""
    wait_for(qtbot, lambda: not quiet.inbox.busy() and len(quiet.inbox_github.listing_calls()) == 1)
    quiet.window.gearButton.click()
    page = phone(quiet.screens[0])
    assert not page.step_done(6) and text_of(page, "phoneStatus").startswith("Waiting for your first share")
    quiet.inbox_github.issues = [issue(101, 1, LINK_A)]
    click(page, "phoneCheckNow")
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == "1 picked up from your phone. The phone route works.")
    assert page.step_done(6) and page.phoneProgress.text() == "0 of 5 done · about 10 minutes, Android"
    assert quiet.store.received_since(0) == 1 and quiet.store.meta_get("phone_setup_done") is None


def test_the_page_counts_down_from_the_windows_own_schedule(quiet, qtbot, clock):
    wait_for(qtbot, lambda: not quiet.inbox.busy() and len(quiet.inbox_github.listing_calls()) == 1)
    quiet.window.gearButton.click()
    page = phone(quiet.screens[0])
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == "Waiting for your first share. Next check in 5 minutes.")
    clock.now = 1000.0 + 150.0
    wait_for(qtbot, lambda: text_of(page, "phoneStatus").endswith("Next check in 3 minutes."))


def test_a_failed_check_shows_the_boards_words_on_the_page_too(quiet, qtbot):
    wait_for(qtbot, lambda: not quiet.inbox.busy() and len(quiet.inbox_github.listing_calls()) == 1)
    quiet.inbox_github.list_answers.append(net.NetError("The connection to the server failed."))
    quiet.window.gearButton.click()
    page = phone(quiet.screens[0])
    click(page, "phoneCheckNow")
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == "Phone inbox: can't reach GitHub. Trying again in 5 minutes.")


def test_the_reminders_renew_opens_settings_at_the_renew_page_and_back_goes_to_the_board(quiet, qtbot, wall):
    wall.now = time_of(2026, 11, 25)
    wait_for(qtbot, lambda: "keys" in quiet.window.notices.keys())
    fix = quiet.window.notices.findChild(QPushButton, "noticeFix")
    assert fix.text() == "Renew…"
    qtbot.mouseClick(fix, Qt.MouseButton.LeftButton)
    screen = quiet.screens[0]
    page = screen.renew_page
    assert page is not None and page.isVisible() and page.backButton.text() == "‹ Board"
    assert not quiet.window.addBox.isVisible()
    page.backButton.click()
    assert quiet.window.addBox.isVisible() and not screen.isVisible()
    assert quiet.window._settings_page is None


def test_the_renew_page_opened_from_the_reminder_shows_the_boards_reminder_sentence(quiet, qtbot, wall):
    wall.now = time_of(2026, 11, 25)
    wait_for(qtbot, lambda: "keys" in quiet.window.notices.keys())
    qtbot.mouseClick(quiet.window.notices.findChild(QPushButton, "noticeFix"), Qt.MouseButton.LeftButton)
    page = quiet.screens[0].renew_page
    assert text_of(page, "renewBannerText") == "Your phone and laptop keys expire on 2 December 2026, in 7 days. Renew both."


def test_the_gear_still_opens_settings_at_the_top_not_at_a_page(quiet):
    quiet.window.gearButton.click()
    screen = quiet.screens[0]
    assert screen.phone_page is None and screen.renew_page is None and screen.saveButton.isVisible()


def test_a_renew_page_step_four_ticks_on_a_real_share_after_step_one(quiet, qtbot, wall):
    wait_for(qtbot, lambda: not quiet.inbox.busy() and len(quiet.inbox_github.listing_calls()) == 1)
    quiet.window.gearButton.click()
    screen = quiet.screens[0]
    page = renew(screen)
    wall.now = time.time()
    click(page, "renewDone1")
    assert text_of(page, "renewStatus") == "Share a post from the phone, then check."
    quiet.inbox_github.issues = [issue(102, 2, "https://www.instagram.com/reel/madeup2/")]
    click(page, "renewCheckNow")
    wait_for(qtbot, lambda: text_of(page, "renewStatus") == "Picked up 1: the phone key works.")
    assert page.step_done(4)


# ---- Renew keys -------------------------------------------------------------------------------------------------------

RENEW_STEPS = {
    1: ("New phone key", "PHONE'S BROWSER",
        "Make it with the same settings (inbox only, Issues read and write, 366 days), paste it into the shortcut, then "
        "delete the old key on GitHub."),
    2: ("New laptop key", "HERE",
        "Make it on GitHub the same way and paste it here. It is checked against the inbox once, then kept in Credential "
        "Manager in place of the old one."),
    3: ("The new expiry date", "HERE", "One date for both keys, as GitHub showed it."),
    4: ("Share one post", "PHONE", "Checks the phone side end to end."),
}


def test_the_renew_page_has_the_header_the_four_steps_and_the_footer_in_the_canvas_words(make, link):
    link.reminder = "Your phone and laptop keys expire on 2 December 2026, in 12 days. Renew both."
    page = renew(make(f"INBOX_REPO={INBOX}\n"))
    assert text_of(page, "renewHeader") == "RENEW BOTH KEYS · 0 OF 4"
    assert text_of(page, "renewBannerText") == link.reminder
    for number, (title, where, text) in RENEW_STEPS.items():
        assert text_of(page, f"renewTitle{number}") == title
        assert text_of(page, f"renewWhere{number}") == where
        assert text_of(page, f"renewText{number}") == text
    assert child(page, QPushButton, "renewGuide1").text() == "Open the guide"
    assert child(page, QPushButton, "renewDone1").text() == "Mark done"
    assert page.renewKey.placeholderText() == "Paste the new laptop key" and page.renewKey.accessibleName() == "New laptop key"
    assert page.renewKey.echoMode() == QLineEdit.EchoMode.Password and page.renewKeyCheck.text() == "Check and save"
    assert page.renewDate.accessibleName() == "New expiry date" and page.renewSaveDate.text() == "Save date"
    assert page.renewCheckNow.text() == "Check now" and page.renewFinish.text() == "Finish"
    assert text_of(page, "renewMessage") == "Do the steps in order; each ticks when it works."


def test_no_banner_when_the_board_has_no_reminder_to_show(make, link):
    page = renew(make(""))
    assert not child(page, QFrame, "renewBanner").isVisible()


def test_step_one_is_a_toggle_and_the_header_counts_the_ticks(make):
    page = renew(make(""))
    click(page, "renewDone1")
    assert child(page, QPushButton, "renewDone1").text() == "Done" and text_of(page, "renewHeader") == "RENEW BOTH KEYS · 1 OF 4"
    click(page, "renewDone1")
    assert child(page, QPushButton, "renewDone1").text() == "Mark done" and text_of(page, "renewHeader") == "RENEW BOTH KEYS · 0 OF 4"


def test_renew_panel_replaces_key_after_check_only(make, qtbot, home, github, canary):
    old = canary[::-1]
    credential.save(old)
    screen = make(f"INBOX_REPO={INBOX}\n")
    page = renew(screen)
    github.routes[("GET", INBOX_PATH)] = response(401, {"message": "Bad credentials"})
    page.renewKey.setText(canary)
    page.renewKeyCheck.click()
    assert page.renewKey.text() == ""  # gone from the field the moment it was pressed
    settle(qtbot, screen)
    assert credential.load() == old and not page.step_done(2)  # a refused key replaces nothing
    assert text_of(page, "renewMessage") == "The key was refused"
    github.routes[("GET", INBOX_PATH)] = response(200, {"private": True})
    github.block = threading.Event()
    page.renewKey.setText(canary)
    page.renewKeyCheck.click()
    assert github.entered.wait(5)
    assert credential.load() == old  # nothing is replaced before GitHub has answered
    github.block.set()
    settle(qtbot, screen)
    assert credential.load() == canary and page.step_done(2)
    assert text_of(page, "renewMessage") == "Laptop key works. The old one was replaced."
    assert github.calls[-2:] == [("GET", INBOX_PATH, canary, None), ("GET", ISSUES_PATH, canary, None)]
    assert text_of(page, "renewHeader") == "RENEW BOTH KEYS · 1 OF 4"


@pytest.mark.parametrize("path, answer, words", [
    (INBOX_PATH, response(403, {"message": "x"}), f"The key can't see {INBOX}"),
    (INBOX_PATH, net.NetError("The connection to the server failed."), "No internet connection"),
    (INBOX_PATH, response(200, {"private": False}), "The inbox must be a private repository"),
    (INBOX_PATH, response(500), UNUSABLE),
    (ISSUES_PATH, response(404, NOT_FOUND), f"The key can't read the issues of {INBOX}"),
])
def test_the_renew_check_gives_settings_words_and_keeps_the_old_key(make, qtbot, github, canary, path, answer, words):
    credential.save(canary[::-1])
    screen = make(f"INBOX_REPO={INBOX}\n")
    page = renew(screen)
    github.routes[("GET", path)] = answer
    page.renewKey.setText(canary)
    page.renewKeyCheck.click()
    settle(qtbot, screen)
    assert text_of(page, "renewMessage") == words and credential.load() == canary[::-1]
    assert not page.step_done(2) and canary not in " ".join(every_text(screen))


@pytest.mark.parametrize("key, words", [
    ("", "Paste the new laptop key first."), ("  ", "Paste the new laptop key first."),
    ("has a space", "That does not look like a GitHub key."),
])
def test_the_renew_check_needs_a_key_of_the_right_shape_and_sends_nothing_otherwise(make, github, key, words):
    page = renew(make(f"INBOX_REPO={INBOX}\n"))
    page.renewKey.setText(key)
    page.renewKeyCheck.click()
    assert github.calls == [] and text_of(page, "renewMessage") == words and page.renewKey.text() == ""


def test_the_renew_check_uses_the_saved_inbox_and_answers_settings_words_for_an_unsaved_change(make, github, canary):
    screen = make(f"INBOX_REPO={INBOX}\n")
    screen.inboxEdit.setText("new/place")  # typed in Settings, not saved
    page = renew(screen)
    page.renewKey.setText(canary)
    page.renewKeyCheck.click()
    assert github.calls == [] and credential.load() is None
    assert text_of(page, "renewMessage") == "Save the inbox name first, then replace the key."


def test_the_renew_check_without_any_inbox_asks_for_the_name(make, github, canary):
    page = renew(make(""))
    page.renewKey.setText(canary)
    page.renewKeyCheck.click()
    assert github.calls == [] and text_of(page, "renewMessage") == "Type the inbox name (owner/name) first."


def test_a_renew_key_is_not_kept_when_the_inbox_in_settings_is_edited_during_the_check(make, qtbot, github, canary):
    credential.save(canary[::-1])
    screen = make(f"INBOX_REPO={INBOX}\n")
    page = renew(screen)
    github.block = threading.Event()
    page.renewKey.setText(canary)
    page.renewKeyCheck.click()
    assert github.entered.wait(5)
    screen.inboxEdit.setText("someone/elsewhere")
    github.block.set()
    settle(qtbot, screen)
    assert credential.load() == canary[::-1] and not page.step_done(2)
    assert text_of(page, "renewMessage") == ("The inbox name changed while the key was checked, so the key was not kept. "
                                             "Check it again.")


def test_step_three_saves_the_date_at_once_and_ticks_with_the_canvas_words(make, home, saved):
    screen = make("INBOX_REPO=someone/inbox\n")
    page = renew(screen)
    page.renewDate.setText("2027-11-21")
    page.renewSaveDate.click()
    assert read_file(home) == "INBOX_REPO=someone/inbox\nKEYS_EXPIRE_ON=2027-11-21\n"
    assert page.step_done(3) and text_of(page, "renewMessage") == "Date saved: 21 Nov 2027."
    assert saved == [{"KEYS_EXPIRE_ON": "2027-11-21"}]
    page.backButton.click()
    assert screen.expiryEdit.text() == "2027-11-21" and not screen.has_changes()


@pytest.mark.parametrize("typed", ["", "soon", "2027-13-40", "2027/11/21"])
def test_step_three_refuses_a_bad_date_and_saves_nothing(make, home, saved, typed):
    screen = make("INBOX_REPO=someone/inbox\n")
    page = renew(screen)
    page.renewDate.setText(typed)
    page.renewSaveDate.click()
    assert not page.step_done(3) and text_of(page, "renewMessage") == "Pick a date."
    assert read_file(home) == "INBOX_REPO=someone/inbox\n" and saved == []
    assert child(page, QLabel, "renewMessage").property("kind") == "bad"


def test_typing_in_the_date_field_unticks_step_three(make):
    page = renew(make(""))
    page.renewDate.setText("2027-11-21")
    page.renewSaveDate.click()
    assert page.step_done(3)
    page.renewDate.setText("2027-11-22")
    assert not page.step_done(3)


def test_step_four_before_step_one_says_renew_the_phone_key_first(make, link, home, canary):
    route(link, home, canary)
    page = renew(make(None))
    assert text_of(page, "renewStatus") == "Renew the phone key first."
    click(page, "renewCheckNow")
    assert link.checks == 0
    assert text_of(page, "renewMessage") == "The phone still has the old key; renew it first."
    assert child(page, QLabel, "renewMessage").property("kind") == "bad"


def test_step_four_ticks_only_on_a_receipt_after_step_one(make, qtbot, link, home, canary):
    route(link, home, canary)
    link.receipts = [4000.0]  # an older share, before step 1 is marked
    page = renew(make(None))
    link.now = 5000.0
    click(page, "renewDone1")
    assert text_of(page, "renewStatus") == "Share a post from the phone, then check."
    qtbot.wait(60)
    assert not page.step_done(4)
    click(page, "renewCheckNow")
    assert link.checks == 1
    link.receipts.append(4999.0)  # just before step 1: still not
    qtbot.wait(60)
    assert not page.step_done(4)
    link.receipts.append(5001.0)
    wait_for(qtbot, lambda: text_of(page, "renewStatus") == "Picked up 1: the phone key works.")
    assert page.step_done(4) and text_of(page, "renewMessage") == "Phone side works."
    link.receipts.append(5002.0)
    wait_for(qtbot, lambda: text_of(page, "renewStatus") == "Picked up 2: the phone key works.")


def test_unticking_step_one_takes_step_four_away_again(make, qtbot, link, home, canary):
    route(link, home, canary)
    page = renew(make(None))
    click(page, "renewDone1")
    link.receipts = [link.now + 1]
    wait_for(qtbot, lambda: page.step_done(4))
    click(page, "renewDone1")
    wait_for(qtbot, lambda: not page.step_done(4))
    assert text_of(page, "renewStatus") == "Renew the phone key first."


def test_step_four_shows_checking_and_the_boards_problem_words(make, qtbot, link, home, canary):
    route(link, home, canary)
    page = renew(make(None))
    click(page, "renewDone1")
    link.checking = True
    wait_for(qtbot, lambda: text_of(page, "renewStatus") == "Checking…")
    link.checking = False
    link.problem = "Phone inbox: GitHub isn't answering. Trying again in 5 minutes."
    wait_for(qtbot, lambda: text_of(page, "renewStatus") == link.problem)


def test_step_four_has_check_now_off_without_an_inbox_and_a_key(make, link, home, canary):
    route(link, home, canary, "", False)
    page = renew(make(None))
    assert not child(page, QPushButton, "renewCheckNow").isEnabled()
    assert text_of(page, "renewStatus") == "Save the inbox name and laptop key first."


def test_renew_finish_names_steps_left(make, home, link, canary):
    route(link, home, canary)
    write_file(home, f"INBOX_REPO={INBOX}\nKEYS_EXPIRE_ON=2026-12-02\n")
    screen = make(None)
    page = renew(screen)
    click(page, "renewFinish")
    assert text_of(page, "renewMessage") == ("Not finished: new phone key, new laptop key, the new expiry date, share one "
                                             "post. A key left old stops on 2 Dec.")
    assert child(page, QLabel, "renewMessage").property("kind") == "bad" and page.isVisible()
    click(page, "renewDone1")
    page.renewDate.setText("2027-11-21")
    page.renewSaveDate.click()
    click(page, "renewFinish")
    assert text_of(page, "renewMessage") == "Not finished: new laptop key, share one post. A key left old stops on 2 Dec."


def test_the_warning_names_the_date_in_force_when_the_page_opened_not_the_new_one(make, home):
    screen = make(f"INBOX_REPO={INBOX}\nKEYS_EXPIRE_ON=2026-12-02\n")
    page = renew(screen)
    page.renewDate.setText("2027-11-21")
    page.renewSaveDate.click()  # the new date is saved; the old one is what a key left old still stops on
    click(page, "renewFinish")
    assert text_of(page, "renewMessage").endswith("A key left old stops on 2 Dec.")


def test_finish_without_a_date_in_force_names_the_steps_and_no_date(make):
    page = renew(make(""))
    click(page, "renewFinish")
    assert text_of(page, "renewMessage") == ("Not finished: new phone key, new laptop key, the new expiry date, share one "
                                             "post.")


def test_finish_with_all_four_says_both_keys_are_renewed_and_the_page_stays_open(make, qtbot, link, home, github, canary):
    credential.save(canary[::-1])
    write_file(home, f"INBOX_REPO={INBOX}\nKEYS_EXPIRE_ON=2026-12-02\n")
    link.reminder = "Your phone and laptop keys expire on 2 December 2026, in 12 days. Renew both."
    screen = make(None)
    page = renew(screen)
    click(page, "renewDone1")
    page.renewKey.setText(canary)
    page.renewKeyCheck.click()
    settle(qtbot, screen)
    page.renewDate.setText("2027-11-21")
    page.renewSaveDate.click()
    link.receipts = [link.now + 1]
    wait_for(qtbot, lambda: text_of(page, "renewHeader") == "RENEW BOTH KEYS · 4 OF 4")
    assert page.step_done(4)
    click(page, "renewFinish")
    assert text_of(page, "renewMessage") == "Both keys renewed."
    assert text_of(page, "renewBannerText") == ("Both keys renewed. They expire on 21 Nov 2027; the reminder starts 14 days "
                                                "before.")
    assert page.isVisible() and screen.left == []  # it stays open
    click(page, "renewDone1")  # a step un-ticked afterwards: the keys are not renewed any more, the reminder is back
    wait_for(qtbot, lambda: text_of(page, "renewBannerText") == link.reminder)
    assert not page._banner_tick.isVisible()


def renewed_but(page, qtbot, screen, canary, link, last):
    """Steps done in an order that ends with ``last`` ("receipt" or "date")."""
    click(page, "renewDone1")
    page.renewKey.setText(canary)
    page.renewKeyCheck.click()
    settle(qtbot, screen)

    def date():
        page.renewDate.setText("2027-11-21")
        page.renewSaveDate.click()

    def receipt():
        link.receipts = [link.now + 1]
        wait_for(qtbot, lambda: text_of(page, "renewStatus").startswith("Picked up"))

    for step in ((receipt, date) if last == "date" else (date, receipt)):
        step()


@pytest.mark.parametrize("last", ["receipt", "date"])
def test_the_footer_says_all_four_done_whichever_step_finished_last_and_goes_back_when_one_is_unticked(
        make, qtbot, link, home, canary, last):
    credential.save(canary[::-1])
    write_file(home, f"INBOX_REPO={INBOX}\nKEYS_EXPIRE_ON=2026-12-02\n")
    screen = make(None)
    page = renew(screen)
    renewed_but(page, qtbot, screen, canary, link, last)
    wait_for(qtbot, lambda: text_of(page, "renewMessage") == "All four done.")
    assert text_of(page, "renewHeader") == "RENEW BOTH KEYS · 4 OF 4"
    assert child(page, QLabel, "renewMessage").property("kind") != "bad"
    click(page, "renewFinish")
    assert text_of(page, "renewMessage") == "Both keys renewed."  # only after Finish, while all four are done
    click(page, "renewDone1")  # one un-ticked after Finish: nothing is renewed any more, the footer names the steps left
    wait_for(qtbot, lambda: text_of(page, "renewMessage").startswith("Not finished:"))
    assert text_of(page, "renewMessage") == "Not finished: new phone key, share one post. A key left old stops on 2 Dec."
    assert text_of(page, "renewHeader") == "RENEW BOTH KEYS · 2 OF 4"  # the header and the footer say the same
    assert child(page, QLabel, "renewMessage").property("kind") != "bad"  # nothing went wrong: it is just where things stand
    click(page, "renewDone1")  # ticked again: the state is entered again
    link.receipts = [link.now + 1]
    wait_for(qtbot, lambda: text_of(page, "renewMessage") == "All four done.")


def test_the_footer_leaves_all_four_done_when_a_step_is_unticked_before_finish_too(make, qtbot, link, home, canary):
    credential.save(canary[::-1])
    write_file(home, f"INBOX_REPO={INBOX}\nKEYS_EXPIRE_ON=2026-12-02\n")
    screen = make(None)
    page = renew(screen)
    renewed_but(page, qtbot, screen, canary, link, "receipt")
    wait_for(qtbot, lambda: text_of(page, "renewMessage") == "All four done.")
    page.renewDate.setText("2027-12-31")  # typed over the saved date: that step is not done any more
    assert text_of(page, "renewHeader") == "RENEW BOTH KEYS · 3 OF 4"
    assert text_of(page, "renewMessage") == "Not finished: the new expiry date. A key left old stops on 2 Dec."


def test_renew_progress_is_not_kept_across_a_restart(make, link):
    page = renew(make(""))
    click(page, "renewDone1")
    assert link.meta == {}
    assert not renew(make("")).step_done(1)


# ---- the key already saved is not a new key (renew only) ---------------------------------------------------------------

def test_renew_does_not_take_the_key_already_saved_as_the_new_one(make, qtbot, github, canary, monkeypatch):
    credential.save(canary)
    screen = make(f"INBOX_REPO={INBOX}\n")
    page = renew(screen)
    compared = []
    real = phone_screen.hmac.compare_digest
    monkeypatch.setattr(phone_screen.hmac, "compare_digest", lambda a, b: compared.append(1) or real(a, b))
    page.renewKey.setText(canary)  # the old key, still valid on GitHub: it would pass the check
    page.renewKeyCheck.click()
    settle(qtbot, screen)
    # compared with the stored one in constant time, and refused before anything is sent to GitHub
    assert github.calls == [] and compared == [1]
    assert text_of(page, "renewMessage") == "That is the key already saved. Paste the new one."
    assert child(page, QLabel, "renewMessage").property("kind") == "bad"
    assert not page.step_done(2) and credential.load() == canary and page.renewKey.text() == ""
    assert text_of(page, "renewHeader") == "RENEW BOTH KEYS · 0 OF 4"
    click(page, "renewFinish")
    assert text_of(page, "renewMessage").startswith("Not finished: new phone key, new laptop key")
    page.renewKey.setText(canary[::-1])  # a different key still replaces it
    page.renewKeyCheck.click()
    settle(qtbot, screen)
    assert page.step_done(2) and credential.load() == canary[::-1]
    assert canary not in " ".join(every_text(screen))


def test_the_phone_page_and_settings_replace_key_keep_taking_the_same_key(make, qtbot, github, canary):
    credential.save(canary)
    screen = make(f"INBOX_REPO={INBOX}\n")
    page = phone(screen)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    assert text_of(page, "phoneKeyResult") == f"Laptop key works: it can read {INBOX}. Saved in Credential Manager."
    page.backButton.click()
    screen.keyReplace.click()
    screen.keyEdit.setText(canary)
    screen.keyCheck.click()
    settle(qtbot, screen)
    assert text_of(screen, "keyResult") == "Laptop key can read the inbox" and credential.load() == canary


# ---- an empty check reports (the page is told what the finished check found) ------------------------------------------

NOTHING = "Checked: nothing in the inbox yet. Next check in 4 minutes."


def test_an_empty_check_says_nothing_yet_in_the_status_and_the_footer_and_a_later_receipt_still_ticks(
        make, qtbot, link, home, canary):
    route(link, home, canary)
    page = phone(make(None))
    click(page, "phoneDone5")
    click(page, "phoneCheckNow")
    assert text_of(page, "phoneReply") == "› Checking the phone inbox now."
    link.checking = True
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == "Checking…")
    link.checking = False
    link.listed = 1  # the check read the list and found nothing for this page
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == NOTHING)
    assert text_of(page, "phoneReply") == f"› {NOTHING}"
    assert child(page, QLabel, "phoneStatus").property("kind") != "bad" and not page.step_done(6)
    link.receipts = [100.0]  # GitHub's list caught up with the share: the next check finds it
    link.listed = 2
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == "1 picked up from your phone. The phone route works.")
    assert page.step_done(6) and text_of(page, "phoneReply") == "› Picked up 1 from your phone. It is in the line now."


def test_a_check_before_the_share_was_marked_or_before_the_page_opened_does_not_say_nothing_yet(make, link, home, canary):
    route(link, home, canary)
    link.listed = 3  # earlier checks
    page = phone(make(None))
    assert text_of(page, "phoneStatus") == "Waiting for your first share. Next check in 4 minutes."
    click(page, "phoneDone5")
    assert text_of(page, "phoneStatus") == "Not checked since your share. Next check in 4 minutes."


def test_a_scheduled_empty_check_while_the_page_is_open_says_so_too(make, qtbot, link, home, canary):
    route(link, home, canary)
    page = phone(make(None))
    link.listed = 1
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == NOTHING)


def test_a_check_that_ended_with_a_problem_puts_the_problem_in_the_footer(make, qtbot, link, home, canary):
    route(link, home, canary)
    page = phone(make(None))
    click(page, "phoneCheckNow")
    link.checking = True
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == "Checking…")
    link.problem = "Phone inbox: can't reach GitHub. Trying again in 5 minutes."
    link.checking = False
    wait_for(qtbot, lambda: text_of(page, "phoneReply") == f"› {link.problem}")
    assert child(page, QLabel, "phoneReply").property("kind") == "bad"


def test_renew_step_four_says_nothing_yet_after_an_empty_check_and_a_later_receipt_still_ticks(make, qtbot, link, home, canary):
    route(link, home, canary)
    link.listed = 5  # a check before step 1 says nothing about the phone's new key
    page = renew(make(None))
    click(page, "renewDone1")
    assert text_of(page, "renewStatus") == "Share a post from the phone, then check."
    click(page, "renewCheckNow")
    link.checking = True
    wait_for(qtbot, lambda: text_of(page, "renewStatus") == "Checking…")
    link.checking = False
    link.listed = 6
    wait_for(qtbot, lambda: text_of(page, "renewStatus") == NOTHING)
    assert text_of(page, "renewMessage") == NOTHING and not page.step_done(4)
    link.receipts = [link.now + 1]
    link.listed = 7
    wait_for(qtbot, lambda: text_of(page, "renewStatus") == "Picked up 1: the phone key works.")
    assert page.step_done(4) and text_of(page, "renewMessage") == "Phone side works."


def test_an_empty_check_reports_through_the_real_window_and_inbox_checks(quiet, qtbot):
    wait_for(qtbot, lambda: not quiet.inbox.busy() and len(quiet.inbox_github.listing_calls()) == 1)
    quiet.window.gearButton.click()
    page = phone(quiet.screens[0])
    click(page, "phoneCheckNow")
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == "Checked: nothing in the inbox yet. Next check in 5 minutes.")
    assert text_of(page, "phoneReply") == "› Checked: nothing in the inbox yet. Next check in 5 minutes."
    quiet.inbox_github.issues = [issue(101, 1, LINK_A)]
    click(page, "phoneCheckNow")
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == "1 picked up from your phone. The phone route works.")


# ---- coming back to Settings from a page ------------------------------------------------------------------------------

@pytest.mark.parametrize("saved_before", [False, True])
def test_settings_shows_the_saved_key_inbox_and_date_when_the_person_comes_back_from_the_phone_page(
        make, qtbot, home, github, canary, saved_before):
    credential.delete()
    screen = make(f"INBOX_REPO={INBOX}\n" if saved_before else "")
    assert text_of(screen, "keyStatus") == ("No laptop key saved yet." if saved_before
                                            else "No phone inbox set up, so no laptop key is used.")
    page = phone(screen)
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    page.phoneExpiry.setText("2027-11-11")
    click(page, "phoneDone4")
    page.backButton.click()
    assert text_of(screen, "keyStatus") == "A laptop key is saved on this laptop."
    assert screen.inboxEdit.text() == INBOX and screen.expiryEdit.text() == "2027-11-11"
    assert text_of(screen, "expiryDays") == "356 days left" and not screen.has_changes()


def test_the_same_for_the_renew_page(make, qtbot, github, canary):
    credential.delete()
    screen = make(f"INBOX_REPO={INBOX}\n")
    page = renew(screen)
    page.renewKey.setText(canary)
    page.renewKeyCheck.click()
    settle(qtbot, screen)
    page.renewDate.setText("2027-11-21")
    page.renewSaveDate.click()
    page.backButton.click()
    assert text_of(screen, "keyStatus") == "A laptop key is saved on this laptop."
    assert screen.expiryEdit.text() == "2027-11-21"


def test_a_field_the_person_edited_and_did_not_save_keeps_its_text_when_a_page_saves_another_value(make, qtbot, github,
                                                                                                    canary):
    screen = make(f"INBOX_REPO={INBOX}\n")
    screen.expiryEdit.setText("2030-01-01")  # typed in Settings, not saved
    page = phone(screen)
    page.phoneExpiry.setText("2027-11-11")
    click(page, "phoneDone4")
    page.backButton.click()
    assert screen.expiryEdit.text() == "2030-01-01" and screen.has_changes()
    assert screen.saved_settings().keys_expire_on == date(2027, 11, 11)


# ---- the back buttons -------------------------------------------------------------------------------------------------

def test_the_back_button_of_each_page_goes_where_it_was_opened_from(make):
    screen = make("")
    page = phone(screen)
    assert page.backButton.text() == "‹ Settings"
    page.backButton.click()
    assert screen.saveButton.isVisible() and screen.left == [] and screen.phone_page is page  # still open, no leave
    screen.keysRenew.click()
    assert screen.renew_page.backButton.text() == "‹ Settings"
    screen.renew_page.backButton.click()
    assert screen.saveButton.isVisible() and screen.left == []
    renew(screen, "board")
    assert screen.renew_page.backButton.text() == "‹ Board"
    screen.renew_page.backButton.click()
    assert screen.left == [""]  # leaves Settings for the board, saying nothing


def test_leaving_a_page_never_asks_even_with_unsaved_changes_in_settings_and_they_survive_the_visit(make):
    asked = []
    screen = make("", ask_unsaved=lambda parent: asked.append(1) or "cancel")
    screen.themeChoice.setCurrentText("Light")
    screen.wordEdit.setText("Obsidian")
    screen.wordAdd.click()
    page = phone(screen)
    page.backButton.click()
    assert asked == [] and screen.has_changes() and screen.themeChoice.currentText() == "Light"
    renew(screen).backButton.click()
    assert asked == [] and screen.has_changes()


def test_a_save_of_settings_after_a_page_visit_does_not_ask_about_a_hand_edit_it_did_not_make(make, home):
    asked = []
    screen = make("", ask_replace=lambda parent: asked.append(1) or False)
    page = phone(screen)
    page.phoneExpiry.setText("2027-11-11")
    click(page, "phoneDone4")
    page.backButton.click()
    screen.themeChoice.setCurrentText("Light")
    screen.saveButton.click()
    assert asked == [] and "THEME=Light" in read_file(home) and "KEYS_EXPIRE_ON=2027-11-11" in read_file(home)


def test_a_screen_with_both_pages_opened_and_a_check_out_is_freed_at_once_not_by_the_garbage_collector(make, github, canary):
    # As Settings' own test says: a Qt object caught in a reference cycle is freed by Python's collector at a moment and on a
    # thread Qt does not expect. The pages' buttons and timers must not hold the page, nor the page its own answers to come.
    github.block = threading.Event()
    gc.disable()
    try:
        screen = make("")
        make.kept.clear()  # this test holds the screen itself
        page = phone(screen)
        page.phoneInbox.setText(INBOX)
        type_key(page, canary)
        page.phoneKeyCheck.click()
        assert github.entered.wait(5)
        other = renew(screen)
        busy = page.busy()
        gone = [weakref.ref(screen), weakref.ref(page), weakref.ref(other)]
        del screen, page, other
        freed = [each() is None for each in gone]
    finally:
        gc.enable()
        github.block.set()
    assert busy and freed == [True, True, True]


def test_closing_settings_with_a_page_open_stops_its_timer_and_its_checks(make, qtbot, github, canary):
    screen = make("")
    page = phone(screen)
    github.block = threading.Event()
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    assert github.entered.wait(5) and page.busy()
    screen.close()
    assert not page.busy() and not page._timer.isActive()
    github.block.set()


# ---- the key is never shown or logged ---------------------------------------------------------------------------------

def test_the_key_is_never_on_the_screen_in_a_file_or_in_the_log_for_either_page(make, qtbot, tmp_path, home, github, canary,
                                                                                link, saved, caplog):
    caplog.set_level(logging.DEBUG)
    logging.getLogger("transcript_shelf.phone_screen").warning("capture check %s", "marker")
    assert "capture check marker" in caplog.text
    screen = make("# mine\n")
    seen: list[str] = []
    page = phone(screen)
    for answer in (response(401, {"message": "Bad credentials"}), net.NetError("The connection to the server failed."),
                   response(403, {}), response(200, {"private": True})):
        github.routes[("GET", INBOX_PATH)] = answer
        page.phoneInbox.setText(INBOX)
        type_key(page, canary)
        page.phoneKeyCheck.click()
        settle(qtbot, screen)
        seen += every_text(screen)
    again = renew(screen)
    new = canary[::-1]  # a renewal brings a different key: the one just saved is refused before GitHub is asked
    before = len(github.calls)
    for answer in (response(401, {"message": "Bad credentials"}), response(200, {"private": True})):
        github.routes[("GET", INBOX_PATH)] = answer
        again.renewKey.setText(new)
        again.renewKeyCheck.click()
        settle(qtbot, screen)
        seen += every_text(screen)
    # both renewal answers were really exercised: GitHub received the new key (the repository, then, for the good one, the issues)
    assert [key for _, _, key, _ in github.calls[before:]] == [new] * 3
    assert again.step_done(2) and text_of(again, "renewMessage") == "Laptop key works. The old one was replaced."
    seen += every_text(screen) + [str(each) for each in saved] + [str(each) for each in link.opened] + screen.left
    seen += [str(link.meta)]
    assert credential.load() == new
    needles = [key.encode(coding) for key in (canary, new) for coding in ("utf-8", "utf-16-le", "utf-16-be")]
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert any(p.name == "settings.env" for p in files)
    for path in files:
        data = path.read_bytes()
        assert not [n for n in needles if n in data], path
    for key in (canary, new):
        assert key not in " ".join(seen) and key[:8] not in " ".join(seen)
        assert key not in caplog.text
    assert page.phoneKey.text() == "" and again.renewKey.text() == ""
    assert not QApplication.clipboard().text().startswith((canary[:6], new[:6]))


def test_the_key_goes_only_to_the_one_github_call(make, qtbot, github, canary):
    screen = make("")
    page = phone(screen)
    page.phoneInbox.setText(INBOX)
    type_key(page, canary)
    page.phoneKeyCheck.click()
    settle(qtbot, screen)
    assert {k for _, _, k, _ in github.calls} == {canary} and len(github.calls) == 2


def test_the_pages_never_use_the_real_credential_target(make):
    screen = make("")
    phone(screen)
    assert credential.target() != credential.PRODUCTION_TARGET


# ---- outside text, both themes and the narrow window ------------------------------------------------------------------

def test_every_label_on_both_pages_is_plain_text_and_the_inbox_name_is_shown_as_typed(make, link):
    screen = make(f"INBOX_REPO={INBOX}\n")
    link.reminder = "Your phone and laptop keys expire on 2 December 2026, in 12 days. Renew both."
    for page in (phone(screen), renew(screen)):
        labels = page.findChildren(QLabel)
        assert len(labels) > 15
        assert {label.textFormat() for label in labels} == {Qt.TextFormat.PlainText}
    assert text_of(screen.phone_page, "phoneInboxName") == INBOX


def test_markup_in_a_name_or_a_problem_is_shown_as_the_characters_it_is(make, qtbot, link, home, canary):
    route(link, home, canary)
    link.problem = '<img src="\\\\host\\share\\p.png"> <b>bold</b>'
    page = phone(make(None))
    wait_for(qtbot, lambda: text_of(page, "phoneStatus") == link.problem)
    assert child(page, QLabel, "phoneStatus").textFormat() == Qt.TextFormat.PlainText


@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("which", ["phone", "renew"])
def test_each_page_fits_every_width_in_both_themes_with_nothing_spilling_to_the_side(make, qtbot, qapp, mode, width, which):
    theme.apply(qapp, mode)
    screen = make(f"INBOX_REPO={INBOX}\nKEYS_EXPIRE_ON=2026-12-02\n")
    page = phone(screen) if which == "phone" else renew(screen)
    screen.resize(width, 700)
    qtbot.wait(40)
    assert screen.minimumSizeHint().width() <= 400
    scroll = child(page, QScrollArea, "pageScroll")
    assert scroll.horizontalScrollBar().maximum() == 0
    assert not page.grab().isNull()
    viewport = scroll.viewport()
    checked = 0
    for widget in [*page.findChildren(QPushButton), *page.findChildren(QLineEdit)]:
        if not widget.isVisibleTo(page) or not scroll.isAncestorOf(widget):
            continue
        corner = widget.mapTo(viewport, QPoint(0, 0))
        assert corner.x() >= 0 and corner.x() + widget.width() <= viewport.width(), widget.objectName()
        checked += 1
    assert checked >= 6  # the walk really found the page's buttons and fields


def test_fields_keep_at_least_two_hundred_pixels_when_the_window_is_the_narrowest(make, qtbot):
    screen = make("")
    page = phone(screen)
    screen.resize(400, 700)
    qtbot.wait(40)
    for name in ("phoneInbox", "phoneKey"):
        assert child(page, QLineEdit, name).width() >= 200, name
    other = renew(screen)
    qtbot.wait(40)
    assert other.renewKey.width() >= 200


def test_with_each_page_open_the_whole_window_still_shrinks_to_the_narrowest_width(rig, qtbot):
    rig.window.gearButton.click()
    screen = rig.screens[0]
    for show in (phone, renew):
        page = show(screen)
        rig.window.resize(400, 520)
        qtbot.wait(40)
        assert rig.window.width() >= 400 and rig.window.minimumSizeHint().width() <= 400
        assert page.isVisible() and not rig.window.grab().isNull()


STATE_PAIRS = [  # every part that shows a state, in the colours the style sheet gives it (3:1 or more; text 4.5:1)
    ("ok", "win", 4.5), ("ok", "panel", 4.5), ("danger", "win", 4.5), ("danger", "panel", 4.5),
    ("muted", "win", 4.5), ("muted", "panel", 4.5), ("text", "win", 4.5), ("accentText", "win", 4.5),
]


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_every_state_colour_the_pages_use_has_enough_contrast_against_its_background(mode):
    t = theme.TOKENS[mode]
    for fore, back, least in STATE_PAIRS:
        assert contrast(t[fore], t[back]) >= least, (mode, fore, back, contrast(t[fore], t[back]))
    # the done mark and the Done button: the ok colour on the window colour, as drawn (border and tick, both 3:1)
    assert contrast(t["ok"], t["win"]) >= 3 and contrast(t["ok"], t["panel"]) >= 3
    assert contrast(t["line"], t["win"]) >= 1.3  # the not-done mark's border is visible, and its number is text (muted)


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_the_done_button_and_status_lines_take_their_colours_from_the_theme(make, qapp, link, mode):
    theme.apply(qapp, mode)
    screen = make("")
    page = phone(screen)
    click(page, "phoneDone1")
    done = child(page, QPushButton, "phoneDone1")
    assert done.property("tone") == "ok"
    assert ("tone=\"ok\"" in qapp.styleSheet()) and theme.TOKENS[mode]["ok"] in qapp.styleSheet()
    click(page, "phoneDone1")
    assert done.property("tone") != "ok"


# ---- screenshots, both themes -----------------------------------------------------------------------------------------

def _shot(widget, folder: Path, name: str, mode: str) -> None:
    QApplication.processEvents()
    image = widget.grab().toImage()
    path = folder / f"{name}-{mode}.png"
    assert image.save(str(path)), path
    assert path.stat().st_size > 4000
    colours = {image.pixelColor(x, y).name() for x in range(0, image.width(), 11) for y in range(0, image.height(), 11)}
    assert len(colours) >= 6, (mode, name)
    body = QColor(theme.TOKENS[mode]["win"])
    assert abs(image.pixelColor(2, image.height() // 2).lightness() - body.lightness()) <= 3  # the page's own colour


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_screenshots_of_both_pages_in_their_main_states(make, qtbot, qapp, tmp_path, link, home, github, canary, mode):
    folder = Path(os.environ["T15_SHOTS"]) if os.environ.get("T15_SHOTS") else tmp_path
    folder.mkdir(parents=True, exist_ok=True)
    theme.apply(qapp, mode)
    credential.save(canary)
    screen = make(f"INBOX_REPO={INBOX}\nKEYS_EXPIRE_ON=2026-12-02\n")
    screen.resize(900, 1500)
    page = phone(screen)
    _shot(screen, folder, "phone-fresh", mode)
    for number in (1, 2, 5):
        click(page, f"phoneDone{number}")
    link.receipts = [100.0]
    qtbot.wait(60)
    _shot(screen, folder, "phone-arrived", mode)
    link.receipts = []
    link.problem = "Phone inbox: the laptop key was refused. Make a new one (phone guide, renewing keys)."
    qtbot.wait(60)
    _shot(screen, folder, "phone-problem", mode)
    link.problem = ""
    link.reminder = "Your phone and laptop keys expire on 2 December 2026, in 12 days. Renew both."
    other = renew(screen)
    screen.resize(900, 900)
    _shot(screen, folder, "renew-fresh", mode)
    click(other, "renewDone1")
    link.receipts = [link.now + 1]
    qtbot.wait(60)
    other.renewKey.setText(canary[::-1])  # a different key: the one already saved is refused as the new one
    other.renewKeyCheck.click()
    settle(qtbot, screen)
    assert github.calls[-1][2] == canary[::-1] and credential.load() == canary[::-1]
    other.renewDate.setText("2027-11-21")
    other.renewSaveDate.click()
    click(other, "renewFinish")
    # the picture is only of the finished state if it really is one
    assert text_of(other, "renewHeader") == "RENEW BOTH KEYS · 4 OF 4"
    assert text_of(other, "renewMessage") == "Both keys renewed."
    _shot(screen, folder, "renew-finished", mode)
    click(other, "renewDone1")
    click(other, "renewFinish")
    _shot(screen, folder, "renew-not-finished", mode)
    screen.resize(400, 900)
    _shot(screen, folder, "renew-narrow", mode)
