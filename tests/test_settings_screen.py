"""The Settings screen: what it shows from the settings file, what Save writes, the laptop key check, the backup test,
the programs found, the theme, the version check, and that it replaces the board inside the window while the line keeps
running. Offscreen Qt. GitHub is always the fake passed in (``tests/fake_github.py``); the Credential Manager is the
real one under the per-test target the autouse fixture swaps in; the background thread is the real one.

The screen is built with its dialogs and its folder picker replaced by recorders, so no box is ever opened."""

import gc
import logging
import subprocess
import threading
import time
import weakref
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from fake_github import NOT_FOUND, FakeGitHub, response
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QLineEdit, QListWidget, QPushButton, QScrollArea, QWidget
from test_switcher import FakeSwitch
from test_window import FakeLine

from transcript_shelf import _version, credential, net, settings_screen, theme
from transcript_shelf.background import Background
from transcript_shelf.engine_setup import SetupResult
from transcript_shelf.gate import WorkerGate
from transcript_shelf.notices import Notice
from transcript_shelf.progress import ProgressBox
from transcript_shelf.proc import Result, run
from transcript_shelf.settings import file_stamp, load_settings, write_values
from transcript_shelf.settings_screen import SettingsScreen, join_words, split_words
from transcript_shelf.switcher import DeviceSwitcher
from transcript_shelf.window import MainWindow

TODAY = date(2026, 11, 20)
INBOX = "someone/inbox"
INBOX_PATH = "/repos/someone/inbox"
ISSUES_PATH = "/repos/someone/inbox/issues?per_page=1"
SECTIONS = ("transcripts", "backup", "phone", "words", "programs", "look", "closing", "updates")
PROGRAMS_OK = {"ffmpeg": r"C:\ff\ffmpeg.exe", "ffprobe": r"C:\ff\ffprobe.exe", "git": r"C:\git\git.exe",
               "deno": r"C:\deno\deno.exe"}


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


class Asks:
    """The two questions the screen can put to the person, answered from a list, and recorded."""

    def __init__(self):
        self.unsaved: list[str] = []
        self.replace_answers: list[bool] = []
        self.unsaved_asked = 0
        self.replace_asked = 0

    def ask_unsaved(self, parent) -> str:
        self.unsaved_asked += 1
        return self.unsaved.pop(0) if self.unsaved else "cancel"

    def ask_replace(self, parent) -> bool:
        self.replace_asked += 1
        return self.replace_answers.pop(0) if self.replace_answers else False


@pytest.fixture
def asks():
    return Asks()


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def github():
    return FakeGitHub({("GET", INBOX_PATH): response(200, {"private": True}),
                       ("GET", ISSUES_PATH): response(200, [])})  # a private inbox whose issues the key can read


@pytest.fixture
def which():
    table = dict(PROGRAMS_OK)
    return lambda name: table.get(name)


def write_file(home: Path, text: str) -> None:
    (home / "settings.env").write_bytes(text.encode("utf-8"))


def read_file(home: Path) -> str:
    return (home / "settings.env").read_bytes().decode("utf-8")


@pytest.fixture
def make(qtbot, tmp_path, home, bg, github, asks, which):
    def build(text: str | None = "", **overrides) -> SettingsScreen:
        if text is not None:
            write_file(home, text)
        settings = overrides.pop("settings", None) or load_settings(home, {"USERPROFILE": str(tmp_path / "profile")})
        options = dict(submit=bg.submit, github=github, git=lambda *a, **k: Result(128, "", ""), which=which,
                       today=lambda: TODAY, ask_unsaved=asks.ask_unsaved, ask_replace=asks.ask_replace,
                       choose_folder=lambda parent, start: "", poll_ms=10)
        options.update(overrides)
        screen = SettingsScreen(home, settings, **options)
        qtbot.addWidget(screen)
        screen.resize(900, 800)
        screen.show()
        screen.left = []
        screen.leave.connect(screen.left.append)
        return screen

    return build


def child(screen, kind, name):
    found = screen.findChild(kind, name)
    assert found is not None, name
    return found


def text_of(screen, name) -> str:
    return child(screen, QLabel, name).text()


def settle(qtbot, screen):
    """Wait until nothing is out on the background thread."""
    qtbot.waitUntil(lambda: not screen.busy(), timeout=5000)


def every_text(screen) -> list[str]:
    """Every piece of text a person (or a screen reader) could be shown anywhere on the screen."""
    texts = [w.text() for w in screen.findChildren(QLabel)] + [w.text() for w in screen.findChildren(QLineEdit)]
    texts += [w.placeholderText() for w in screen.findChildren(QLineEdit)]
    texts += [w.text() for w in screen.findChildren(QPushButton)]
    texts += [w.item(i).text() for w in screen.findChildren(QListWidget) for i in range(w.count())]
    for w in [screen, *screen.findChildren(QWidget)]:
        texts += [w.toolTip(), w.statusTip(), w.whatsThis(), w.accessibleName(), w.accessibleDescription(),
                  w.windowTitle()]
    assert len(texts) > 50  # the walk really found the screen's widgets
    return texts


# ---- what the screen is made of ----------------------------------------------------------------------------------

def test_each_section_is_one_group_widget_with_a_capital_mono_label(make):
    screen = make()
    assert list(screen.sections) == list(SECTIONS)
    for name, group in screen.sections.items():
        assert isinstance(group, QFrame) and group.objectName() == f"{name}Group" and group.isVisible()
        label = child(group, QLabel, f"{name}Label")
        assert label.text() == label.text().upper() and label.text()
        assert "IBM Plex Mono" in label.font().families() or label.font().family() in ("IBM Plex Mono", "Consolas")


def test_the_backup_group_can_be_hidden_and_the_rest_still_saves(make, home):
    screen = make("# mine\nTRANSCRIPTS_REMOTE=https://github.com/someone/t.git\n")
    screen.sections["backup"].setVisible(False)
    screen.inboxEdit.setText(INBOX)
    screen.saveButton.click()
    assert read_file(home) == "# mine\nTRANSCRIPTS_REMOTE=https://github.com/someone/t.git\nINBOX_REPO=someone/inbox\n"


def test_the_fields_show_what_the_file_holds(make, tmp_path):
    screen = make("TRANSCRIPTS_PATH=D:\\notes\nTRANSCRIPTS_REMOTE=https://github.com/someone/t.git\n"
                  "INBOX_REPO=someone/inbox\nKEYS_EXPIRE_ON=2026-12-02\nTHEME=Light\nWORD_LIST=Claude, n8n.\n")
    assert screen.transcriptsEdit.text() == r"D:\notes"
    assert screen.backupEdit.text() == "https://github.com/someone/t.git"
    assert screen.inboxEdit.text() == "someone/inbox" and screen.expiryEdit.text() == "2026-12-02"
    assert screen.themeChoice.currentText() == "Light"
    assert [screen.wordsList.item(i).text() for i in range(screen.wordsList.count())] == ["Claude", "n8n"]
    assert text_of(screen, "versionLabel") == f"Transcript Shelf {_version.__version__}"


def test_the_defaults_show_when_the_file_is_empty(make, tmp_path):
    screen = make("")
    assert screen.transcriptsEdit.text() == str(tmp_path / "profile" / "projects" / "transcripts")
    assert screen.themeChoice.currentText() == "Dark"
    assert screen.wordsList.count() == 0  # no built-in words: the person adds their own
    assert screen.backupEdit.text() == "" and screen.inboxEdit.text() == "" and screen.expiryEdit.text() == ""


@pytest.mark.parametrize("mode", ["dark", "light"])
@pytest.mark.parametrize("width", [400, 480, 900, 1400])
def test_the_layout_fits_every_width_in_both_themes(make, qtbot, qapp, mode, width):
    theme.apply(qapp, mode)
    screen = make("")
    screen.resize(width, 700)
    qtbot.wait(30)
    assert screen.minimumSizeHint().width() <= 400
    scroll = child(screen, QScrollArea, "settingsScroll")
    assert scroll.horizontalScrollBar().maximum() == 0  # nothing spills to the side
    assert not screen.grab().isNull()
    for group in screen.sections.values():
        assert group.geometry().right() <= scroll.viewport().width()


# ---- Save, Cancel and the file ---------------------------------------------------------------------------------

def test_settings_save_round_trip_keeps_comments(make, home, qtbot, qapp):
    original = ("# my laptop\n\nTRANSCRIPTS_PATH=D:\\notes\n# the speech engine\nENGINE_PATH=D:\\speech\\engine\n"
                "WORD_LIST=Claude, n8n.\n\n# end\n")
    screen = make(original)
    screen.transcriptsEdit.setText(r"E:\other notes")
    screen.backupEdit.setText("https://github.com/someone/t.git")
    screen.inboxEdit.setText(INBOX)
    screen.expiryEdit.setText("2027-02-28")
    screen.themeChoice.setCurrentText("Light")
    screen.wordEdit.setText("Obsidian")
    screen.wordAdd.click()
    screen.saveButton.click()
    assert read_file(home) == ("# my laptop\n\nTRANSCRIPTS_PATH=E:\\other notes\n# the speech engine\n"
                               "ENGINE_PATH=D:\\speech\\engine\nWORD_LIST=Claude, n8n, Obsidian.\n\n# end\n"
                               "TRANSCRIPTS_REMOTE=https://github.com/someone/t.git\nINBOX_REPO=someone/inbox\n"
                               "KEYS_EXPIRE_ON=2027-02-28\nTHEME=Light\n")
    saved = load_settings(home, {})
    assert (saved.transcripts, saved.inbox_repo, saved.keys_expire_on, saved.theme) == (
        Path(r"E:\other notes"), INBOX, date(2027, 2, 28), "Light")
    assert saved.word_list == "Claude, n8n, Obsidian."
    assert len(screen.left) == 1 and "Saved" in screen.left[0]
    assert [p.name for p in home.iterdir()] == ["settings.env"]


def test_what_was_not_changed_is_not_written(make, home):
    text = "# keep\r\nTRANSCRIPTS_PATH=D:\\notes\r\nWORD_LIST = 'Claude', n8n\r\n"
    screen = make(text)
    before = (home / "settings.env").stat().st_mtime_ns
    time.sleep(0.02)
    screen.saveButton.click()
    assert (home / "settings.env").read_bytes() == text.encode() and (home / "settings.env").stat().st_mtime_ns == before
    assert len(screen.left) == 1 and "nothing" in screen.left[0].lower()


def test_save_with_no_file_makes_one(make, home):
    screen = make(None)
    assert not (home / "settings.env").exists()
    screen.themeChoice.setCurrentText("Light")
    screen.saveButton.click()
    assert read_file(home) == "THEME=Light\n"


def test_an_unchanged_default_folder_is_not_pinned_into_the_file(make, home):
    screen = make("# empty\n")
    screen.inboxEdit.setText(INBOX)
    screen.saveButton.click()
    assert read_file(home) == "# empty\nINBOX_REPO=someone/inbox\n"  # TRANSCRIPTS_PATH stays the default, not written


def test_a_cleared_value_goes_back_to_the_default(make, home):
    screen = make("TRANSCRIPTS_REMOTE=https://github.com/someone/t.git\n")
    screen.backupEdit.setText("")
    screen.saveButton.click()
    assert read_file(home) == "TRANSCRIPTS_REMOTE=\n" and load_settings(home, {}).transcripts_remote == ""


@pytest.mark.parametrize("field, value, shown", [
    ("inboxEdit", "justaname", "inbox"), ("inboxEdit", "a/b/c", "inbox"), ("inboxEdit", "https://github.com/a/b", "inbox"),
    ("expiryEdit", "2027-13-01", "date"), ("expiryEdit", "tomorrow", "date"), ("expiryEdit", "20270101", "date"),
])
def test_a_bad_value_is_said_and_nothing_is_written(make, home, field, value, shown):
    screen = make("# mine\n")
    getattr(screen, field).setText(value)
    screen.saveButton.click()
    assert read_file(home) == "# mine\n" and screen.left == []
    assert shown in text_of(screen, "statusLine").lower()


def test_a_folder_name_that_could_add_a_line_is_refused(make, home):
    screen = make("# mine\n")
    screen.transcriptsEdit.setText("D:\\notes\nENGINE_PATH=C:\\evil")
    screen.saveButton.click()
    assert read_file(home) == "# mine\n" and screen.left == []


def test_a_write_that_fails_says_so_and_keeps_the_screen_open(make, home, monkeypatch):
    screen = make("# mine\n")
    screen.themeChoice.setCurrentText("Light")

    def broken(source, target):
        raise PermissionError(13, "denied")

    monkeypatch.setattr("transcript_shelf.settings.os.replace", broken)
    screen.saveButton.click()
    assert read_file(home) == "# mine\n" and screen.left == []
    assert "could not be saved" in text_of(screen, "statusLine")
    assert [p.name for p in home.iterdir()] == ["settings.env"]


def test_a_hand_edit_made_while_the_screen_is_open_is_asked_about(make, home, asks):
    screen = make("WORD_LIST=Claude.\n")
    write_file(home, "WORD_LIST=Claude.\n# I edited this by hand\nENGINE_PATH=D:\\mine\n")
    screen.themeChoice.setCurrentText("Light")
    asks.replace_answers = [False]
    screen.saveButton.click()
    assert asks.replace_asked == 1 and screen.left == []
    assert "I edited this by hand" in read_file(home) and "THEME" not in read_file(home)  # Cancel: nothing replaced
    asks.replace_answers = [True]
    screen.saveButton.click()
    assert asks.replace_asked == 2 and len(screen.left) == 1
    assert read_file(home) == "WORD_LIST=Claude.\n# I edited this by hand\nENGINE_PATH=D:\\mine\nTHEME=Light\n"


def test_the_question_about_a_hand_edit_uses_the_agreed_words():
    assert settings_screen.FILE_CHANGED_QUESTION == ("The settings file changed since you opened Settings. "
                                                     "Replace it with what's on screen?")


def test_no_hand_edit_means_no_question(make, asks):
    screen = make("WORD_LIST=Claude.\n")
    screen.themeChoice.setCurrentText("Light")
    screen.saveButton.click()
    assert asks.replace_asked == 0 and len(screen.left) == 1


def test_unsaved_changes_ask(make, home, asks):
    screen = make("# mine\n")
    screen.backButton.click()  # nothing changed: no question
    assert asks.unsaved_asked == 0 and screen.left == [""]
    screen = make("# mine\n")
    assert screen.has_changes() is False
    screen.themeChoice.setCurrentText("Light")
    assert screen.has_changes() is True
    asks.unsaved = ["cancel"]
    screen.backButton.click()
    assert asks.unsaved_asked == 1 and screen.left == [] and read_file(home) == "# mine\n"  # still here, still unsaved
    asks.unsaved = ["discard"]
    screen.cancelButton.click()
    assert asks.unsaved_asked == 2 and screen.left == [""] and read_file(home) == "# mine\n"
    screen = make("# mine\n")
    screen.themeChoice.setCurrentText("Light")
    asks.unsaved = ["save"]
    screen.backButton.click()
    assert asks.unsaved_asked == 3 and len(screen.left) == 1 and "THEME=Light" in read_file(home)


def test_the_unsaved_question_that_ends_in_save_but_cannot_save_keeps_the_screen(make, home, asks):
    screen = make("# mine\n")
    screen.inboxEdit.setText("nonsense")
    asks.unsaved = ["save"]
    screen.backButton.click()
    assert screen.left == [] and read_file(home) == "# mine\n"


def test_any_kind_of_change_counts_as_unsaved(make):
    changes = [lambda s: s.transcriptsEdit.setText("E:\\x"), lambda s: s.backupEdit.setText("x"),
               lambda s: s.inboxEdit.setText("a/b"), lambda s: s.expiryEdit.setText("2027-01-01"),
               lambda s: s.themeChoice.setCurrentText("System"), lambda s: (s.wordEdit.setText("w"), s.wordAdd.click()),
               lambda s: (s.wordsList.setCurrentRow(0), s.wordRemove.click())]
    for change in changes:
        screen = make("WORD_LIST=Claude.\n")  # a word to remove (a new install has none)
        change(screen)
        assert screen.has_changes(), change
        screen.left.clear()


def test_a_change_put_back_is_no_change(make):
    screen = make("")
    screen.themeChoice.setCurrentText("Light")
    screen.themeChoice.setCurrentText("Dark")
    assert screen.has_changes() is False


def test_choose_picks_a_folder_and_a_cancelled_pick_changes_nothing(make):
    picked = []
    screen = make("TRANSCRIPTS_PATH=D:\\notes\n", choose_folder=lambda parent, start: picked.append(start) or r"E:\picked")
    screen.transcriptsChoose.click()
    assert picked == [r"D:\notes"] and screen.transcriptsEdit.text() == r"E:\picked"
    screen = make("TRANSCRIPTS_PATH=D:\\notes\n", choose_folder=lambda parent, start: "")
    screen.transcriptsChoose.click()
    assert screen.transcriptsEdit.text() == r"D:\notes" and not screen.has_changes()


# ---- the theme -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("choice, expected", [("Light", "light"), ("Dark", "dark")])
def test_the_theme_is_applied_at_save_without_a_restart(make, qapp, choice, expected):
    start = "Dark" if choice == "Light" else "Light"
    theme.apply(qapp, start.lower())
    screen = make(f"THEME={start}\n")
    screen.themeChoice.setCurrentText(choice)
    screen.saveButton.click()
    assert theme.tokens() == theme.TOKENS[expected]
    assert qapp.styleSheet() == theme._STYLE.substitute(theme.TOKENS[expected])
    assert "next time" not in " ".join(every_text(screen)).lower()  # nothing says a restart is needed for the look


def test_system_follows_the_windows_app_theme_when_saved(make, qapp):
    screen = make("")
    screen.themeChoice.setCurrentText("System")
    screen.saveButton.click()
    follows = "light" if qapp.styleHints().colorScheme() == Qt.ColorScheme.Light else "dark"
    assert theme.tokens() == theme.TOKENS[follows]
    assert "THEME=System" in read_file(screen._home)


def test_the_theme_is_not_touched_when_it_was_not_changed(make, qapp, monkeypatch):
    seen = []
    monkeypatch.setattr(theme, "apply", lambda *a, **k: seen.append(a))
    screen = make("")
    screen.inboxEdit.setText(INBOX)
    screen.saveButton.click()
    assert seen == []


def test_the_choices_are_the_three_themes(make):
    screen = make("")
    assert [screen.themeChoice.itemText(i) for i in range(screen.themeChoice.count())] == ["Dark", "Light", "System"]


# ---- the words that come out wrong ---------------------------------------------------------------------------------

def test_a_word_list_round_trips():
    words = "Claude Code, Claude, n8n."
    assert join_words(split_words(words)) == words
    assert split_words("Claude, a=b,  n8n ,") == ["Claude", "a=b", "n8n"]
    assert split_words("") == [] and split_words(" , ,") == [] and split_words(".") == []
    assert join_words(["a", "b"]) == "a, b."
    assert join_words([]) == ""  # no words is an empty line, never a lone full stop


def words_of(screen) -> list[str]:
    return [screen.wordsList.item(i).text() for i in range(screen.wordsList.count())]


def test_word_list_add_remove(make, home):
    screen = make("WORD_LIST=Claude, n8n.\n")
    screen.wordEdit.setText("  Obsidian ")
    screen.wordAdd.click()
    assert words_of(screen) == ["Claude", "n8n", "Obsidian"] and screen.wordEdit.text() == ""
    screen.wordEdit.setText("n8N")  # the same word again, whatever its case
    screen.wordAdd.click()
    assert words_of(screen) == ["Claude", "n8n", "Obsidian"] and "already" in text_of(screen, "statusLine")
    screen.wordsList.setCurrentRow(0)
    screen.wordRemove.click()
    assert words_of(screen) == ["n8n", "Obsidian"]
    screen.saveButton.click()
    assert read_file(home) == "WORD_LIST=n8n, Obsidian.\n"


def test_the_add_box_takes_enter_and_several_words_at_once(make, qtbot):
    screen = make("WORD_LIST=Claude.\n")
    screen.wordEdit.setText("Make, Zapier")
    qtbot.keyClick(screen.wordEdit, Qt.Key.Key_Return)
    assert words_of(screen) == ["Claude", "Make", "Zapier"]


@pytest.mark.parametrize("word", ["", "   ", ",", " , ", "x" * 61, "a\nb", "a\x00b"])
def test_a_word_that_cannot_be_used_is_not_added(make, word):
    screen = make("WORD_LIST=Claude.\n")
    screen.wordEdit.setText(word)
    screen.wordAdd.click()
    assert words_of(screen) == ["Claude"]


def test_remove_with_nothing_chosen_does_nothing(make):
    screen = make("WORD_LIST=Claude.\n")
    screen.wordRemove.click()
    assert words_of(screen) == ["Claude"]


def test_a_list_emptied_saves_as_no_words(make, home, tmp_path):
    told = []
    screen = make("WORD_LIST=Claude.\n", on_saved=told.append)
    screen.wordsList.setCurrentRow(0)
    screen.wordRemove.click()
    screen.saveButton.click()
    assert read_file(home) == "WORD_LIST=\n" and screen.left  # saved, and the screen left for the board
    assert told == [{"WORD_LIST": ""}]  # the running worker is told: no words from the next link
    assert load_settings(home, {"USERPROFILE": str(tmp_path / "profile")}).word_list == ""


def _hint_drawn(words) -> bool:
    """Whether the list's drawing changes when its hint is taken away (the box drawn with and without it)."""
    with_hint = words.viewport().grab().toImage()
    words.hint = ""
    try:
        return words.viewport().grab().toImage() != with_hint
    finally:
        del words.hint  # back to the class's hint


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_an_empty_word_list_shows_a_hint_with_an_example(make, qapp, mode):
    theme.apply(qapp, mode)
    screen = make("")
    screen.resize(900, 1200)
    screen.show()
    hint = screen.wordsList.hint
    assert "like" in hint.lower() and screen.wordsList.accessibleDescription() == hint
    assert _hint_drawn(screen.wordsList)  # the hint is drawn, not an empty box
    screen.wordEdit.setText("Obsidian")
    screen.wordAdd.click()
    assert not _hint_drawn(screen.wordsList)  # never over the words
    screen.wordsList.setCurrentRow(0)
    screen.wordRemove.click()
    assert _hint_drawn(screen.wordsList)  # and back once the last word is removed


def test_a_word_is_shown_as_the_characters_it_is(make):
    screen = make("")
    hostile = '<img src="\\\\host\\share\\p.png">'
    screen.wordEdit.setText(hostile)
    screen.wordAdd.click()
    assert words_of(screen)[-1] == hostile
    assert screen.wordsList.item(screen.wordsList.count() - 1).flags() & Qt.ItemFlag.ItemIsEnabled


def test_new_words_are_for_new_transcripts_and_the_screen_says_so(make):
    assert "new transcripts" in text_of(make(""), "wordsNote").lower()


# ---- the laptop key ---------------------------------------------------------------------------------------------------

def type_key(screen, key):
    screen.keyReplace.click()
    screen.keyEdit.setText(key)


def test_the_words_under_a_field_take_no_room_until_there_are_some(make, qtbot, github):
    screen = make("INBOX_REPO=someone/inbox\n")
    for name in ("backupResult", "keyResult", "versionResult"):
        assert not child(screen, QLabel, name).isVisible(), name
    screen.backupEdit.setText(r"C:\x\remote.git")
    screen.backupTest.click()
    assert screen.backupResult.isVisible()
    screen.backupEdit.setText("")  # editing the address takes the old result away again
    assert not screen.backupResult.isVisible()


def test_the_key_field_is_masked_and_hidden_until_replace_key(make):
    screen = make("INBOX_REPO=someone/inbox\n")
    assert screen.keyReplace.text() == "Replace key…"
    assert not screen.keyEdit.isVisible() and not screen.keyCheck.isVisible()
    screen.keyReplace.click()
    assert screen.keyEdit.isVisible() and screen.keyEdit.echoMode() == QLineEdit.EchoMode.Password
    assert screen.keyEdit.text() == "" and screen.keyCheck.isVisible()


def test_no_inbox_means_credential_manager_is_not_asked(make, monkeypatch, canary):
    # Review finding 23 (outside the fix): with no phone inbox, opening Settings never asks Credential Manager about a key.
    credential.save(canary)  # (the test's own target) a key is there, so only "not asked" explains the no-key words
    asked = []
    real_exists = credential.exists
    monkeypatch.setattr(credential, "exists", lambda: (asked.append(1), real_exists())[1])
    screen = make("")
    assert asked == [] and text_of(screen, "keyStatus") == "No phone inbox set up, so no laptop key is used."
    screen = make("INBOX_REPO=you/transcript-shelf-inbox\n")
    assert asked and text_of(screen, "keyStatus") == "A laptop key is saved on this laptop."


def test_the_key_status_never_shows_the_key(make, canary):
    screen = make("INBOX_REPO=you/transcript-shelf-inbox\n")
    assert text_of(screen, "keyStatus") == "No laptop key saved yet."
    credential.save(canary)
    screen = make("INBOX_REPO=you/transcript-shelf-inbox\n")
    assert text_of(screen, "keyStatus") == "A laptop key is saved on this laptop."
    assert canary not in " ".join(every_text(screen)) and canary[:6] not in " ".join(every_text(screen))


def test_a_key_that_works_is_saved_and_the_field_is_cleared(make, qtbot, github, canary):
    screen = make("INBOX_REPO=someone/inbox\n")
    type_key(screen, canary)
    screen.keyCheck.click()
    assert screen.keyEdit.text() == ""  # gone from the field the moment it was pressed, before any answer
    settle(qtbot, screen)
    assert text_of(screen, "keyResult") == "Laptop key can read the inbox"
    assert credential.load() == canary
    # the inbox must be a private repository the key sees, and the key must be able to read its issues
    assert github.calls == [("GET", INBOX_PATH, canary, None), ("GET", ISSUES_PATH, canary, None)]
    assert screen.keyEdit.text() == "" and not screen.keyEdit.isVisible()
    assert text_of(screen, "keyStatus") == "A laptop key is saved on this laptop."


UNUSABLE = "GitHub did not give an answer this can use. Try again."


@pytest.mark.parametrize("path, answer, words", [
    (INBOX_PATH, response(401, {"message": "Bad credentials"}), "The key was refused"),
    (INBOX_PATH, response(403, {"message": "Resource not accessible"}), f"The key can't see {INBOX}"),
    (INBOX_PATH, response(404, NOT_FOUND), f"The key can't see {INBOX}"),
    (INBOX_PATH, net.NetError("The connection to the server failed."), "No internet connection"),
    (INBOX_PATH, response(500), UNUSABLE),
    (INBOX_PATH, response(302), UNUSABLE),
    (INBOX_PATH, net.NetError(net.REDIRECT_REFUSED, 301), UNUSABLE),
    # a repository the key can see, but not a private one: a public repository is no inbox
    (INBOX_PATH, response(200, {"private": False}), "The inbox must be a private repository"),
    (INBOX_PATH, response(200, {}), "The inbox must be a private repository"),
    (INBOX_PATH, response(200, {"private": "true"}), "The inbox must be a private repository"),
    (INBOX_PATH, response(200, ["x"]), "The inbox must be a private repository"),
    # a private repository whose issues the key cannot read (metadata only): not a key that works
    (ISSUES_PATH, response(403, {"message": "Resource not accessible by personal access token"}),
     f"The key can't read the issues of {INBOX}"),
    (ISSUES_PATH, response(404, NOT_FOUND), f"The key can't read the issues of {INBOX}"),
    (ISSUES_PATH, response(401, {"message": "Bad credentials"}), "The key was refused"),
    (ISSUES_PATH, response(410, {"message": "Issues are disabled for this repo"}), UNUSABLE),
    (ISSUES_PATH, net.NetError("The connection to the server failed."), "No internet connection"),
])
def test_a_key_that_fails_is_not_saved_and_the_field_is_cleared(make, qtbot, github, canary, path, answer, words):
    screen = make("INBOX_REPO=someone/inbox\n")
    github.routes[("GET", path)] = answer
    type_key(screen, canary)
    screen.keyCheck.click()
    assert screen.keyEdit.text() == ""
    settle(qtbot, screen)
    assert text_of(screen, "keyResult") == words
    assert credential.load() is None and text_of(screen, "keyStatus") == "No laptop key saved yet."
    assert screen.keyEdit.text() == "" and canary not in " ".join(every_text(screen))


def test_a_failed_check_keeps_the_key_that_was_saved_before(make, qtbot, github, canary):
    credential.save(canary)
    screen = make("INBOX_REPO=someone/inbox\n")
    github.routes[("GET", INBOX_PATH)] = response(401, {"message": "Bad credentials"})
    type_key(screen, canary[::-1])
    screen.keyCheck.click()
    settle(qtbot, screen)
    assert credential.load() == canary  # replaced only after an answer of 200
    github.routes[("GET", INBOX_PATH)] = response(200, {"private": True})
    type_key(screen, canary[::-1])
    screen.keyCheck.click()
    settle(qtbot, screen)
    assert credential.load() == canary[::-1]


def test_a_key_is_never_replaced_by_one_that_was_only_checked_for_a_public_or_unreadable_inbox(make, qtbot, github, canary):
    credential.save(canary)
    screen = make("INBOX_REPO=someone/inbox\n")
    for answer in (response(200, {"private": False}), response(200, {})):
        github.routes[("GET", INBOX_PATH)] = answer
        type_key(screen, canary[::-1])
        screen.keyCheck.click()
        settle(qtbot, screen)
        assert credential.load() == canary
    github.routes[("GET", INBOX_PATH)] = response(200, {"private": True})
    github.routes[("GET", ISSUES_PATH)] = response(403, {"message": "metadata only"})
    type_key(screen, canary[::-1])
    screen.keyCheck.click()
    settle(qtbot, screen)
    assert credential.load() == canary


def test_a_key_is_only_kept_for_the_inbox_the_settings_already_name(make, qtbot, github, canary):
    """A name typed but not saved could make the check replace the working key of the saved inbox: the person is told to
    save the name first, and nothing is sent."""
    credential.save(canary)
    screen = make("INBOX_REPO=old/name\n")
    screen.inboxEdit.setText("new/place")
    type_key(screen, canary[::-1])
    screen.keyCheck.click()
    settle(qtbot, screen)
    assert github.calls == [] and credential.load() == canary
    assert text_of(screen, "keyResult") == "Save the inbox name first, then replace the key."
    assert screen.keyEdit.text() == ""
    screen.inboxEdit.setText("old/name")  # back to the saved name: the check goes ahead
    github.routes[("GET", "/repos/old/name")] = response(200, {"private": True})
    github.routes[("GET", "/repos/old/name/issues?per_page=1")] = response(200, [])
    type_key(screen, canary[::-1])
    screen.keyCheck.click()
    settle(qtbot, screen)
    assert credential.load() == canary[::-1]


def test_a_key_checked_for_one_name_is_not_kept_when_the_name_changes_during_the_check(make, qtbot, github, canary):
    credential.save(canary)
    screen = make("INBOX_REPO=someone/inbox\n")
    github.block = threading.Event()
    type_key(screen, canary[::-1])
    screen.keyCheck.click()
    assert github.entered.wait(5)
    screen.inboxEdit.setText("someone/elsewhere")  # the inbox on screen changes while the check is out
    github.block.set()
    settle(qtbot, screen)
    assert credential.load() == canary  # the working key stays
    assert text_of(screen, "keyResult") == ("The inbox name changed while the key was checked, so the key was not kept. "
                                            "Check it again.")
    assert screen.keyCheck.isEnabled()


def test_a_key_is_kept_when_the_name_is_typed_over_with_the_same_text_during_the_check(make, qtbot, github, canary):
    screen = make("INBOX_REPO=someone/inbox\n")
    github.block = threading.Event()
    type_key(screen, canary)
    screen.keyCheck.click()
    assert github.entered.wait(5)
    screen.inboxEdit.setText("someone/other")
    screen.inboxEdit.setText("someone/inbox")  # changed and put back before the answer came
    github.block.set()
    settle(qtbot, screen)
    assert credential.load() == canary


@pytest.mark.parametrize("inbox", ["", "justaname", "a/b/c", "https://github.com/a/b", "a b/c"])
def test_no_inbox_name_means_no_call_and_the_field_is_still_cleared(make, qtbot, github, canary, inbox):
    screen = make("")
    screen.inboxEdit.setText(inbox)
    type_key(screen, canary)
    screen.keyCheck.click()
    assert screen.keyEdit.text() == "" and github.calls == []
    assert "inbox" in text_of(screen, "keyResult").lower() and credential.load() is None


@pytest.mark.parametrize("key", ["", "   ", "has a space", "line\nbreak", "ключ", "x" * 300])
def test_a_key_of_a_wrong_shape_is_not_sent_and_not_echoed(make, github, key):
    screen = make("INBOX_REPO=someone/inbox\n")
    type_key(screen, key)
    screen.keyCheck.click()
    assert screen.keyEdit.text() == "" and github.calls == []
    assert key.strip() not in text_of(screen, "keyResult") or not key.strip()
    assert "key" in text_of(screen, "keyResult").lower()


def test_the_key_with_spaces_around_it_from_a_paste_is_trimmed(make, qtbot, github, canary):
    screen = make("INBOX_REPO=someone/inbox\n")
    type_key(screen, f"  {canary}\t")
    screen.keyCheck.click()
    settle(qtbot, screen)
    assert github.calls[0][2] == canary and credential.load() == canary


def test_pressing_check_twice_is_one_check(make, qtbot, github, canary):
    screen = make("INBOX_REPO=someone/inbox\n")
    github.block = threading.Event()
    type_key(screen, canary)
    screen.keyCheck.click()
    assert github.entered.wait(5)
    assert not screen.keyCheck.isEnabled() and text_of(screen, "keyResult") == "Checking…"
    github.block.set()
    settle(qtbot, screen)
    assert len(github.calls) == 2 and screen.keyCheck.isEnabled() is True  # one check: the inbox, then its issues


def test_a_key_that_cannot_be_stored_is_not_called_working(make, qtbot, github, canary, monkeypatch):
    def broken(secret):
        raise credential.CredentialError(credential.SAVE_FAILED)

    monkeypatch.setattr(credential, "save", broken)
    screen = make("INBOX_REPO=someone/inbox\n")
    type_key(screen, canary)
    screen.keyCheck.click()
    settle(qtbot, screen)
    assert text_of(screen, "keyResult") == "The key could not be saved on this laptop."
    assert canary not in " ".join(every_text(screen))


def test_the_key_goes_to_the_check_through_the_one_github_call_only(make, qtbot, github, canary):
    screen = make("INBOX_REPO=someone/inbox\n")
    type_key(screen, canary)
    screen.keyCheck.click()
    settle(qtbot, screen)
    assert [(m, p) for m, p, k, b in github.calls if k] == [("GET", INBOX_PATH), ("GET", ISSUES_PATH)]
    assert {k for _, _, k, _ in github.calls} == {canary}


def test_key_never_in_settings_file_logs_or_errors(make, qtbot, github, canary, home, tmp_path, caplog, asks):
    """The canary key goes through a refused check, a failed call, a check that works (saved) and a Save of the
    settings. Afterwards it is nowhere but the Credential Manager: not in any file of the working folder, any log record,
    any text on the screen, any answer to a question, or the words handed back to the window."""
    caplog.set_level(logging.DEBUG)
    logging.getLogger("transcript_shelf.settings_screen").warning("capture check %s", "marker")
    assert "capture check marker" in caplog.text  # the capture sees this logger, so an empty result below means none
    screen = make("# mine\nINBOX_REPO=someone/inbox\n")
    seen_texts: list[str] = []
    for answer in (response(401, {"message": "Bad credentials"}), net.NetError("The connection to the server failed."),
                   response(403, {}), response(200, {"private": True})):
        github.routes[("GET", INBOX_PATH)] = answer
        type_key(screen, canary)
        screen.keyCheck.click()
        settle(qtbot, screen)
        seen_texts += every_text(screen)
    screen.themeChoice.setCurrentText("Light")
    screen.expiryEdit.setText("2027-01-01")
    screen.saveButton.click()
    seen_texts += screen.left + every_text(screen)
    assert credential.load() == canary
    needles = [canary.encode("utf-8"), canary.encode("utf-16-le"), canary.encode("utf-16-be")]
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert any(p.name == "settings.env" for p in files)
    for path in files:
        data = path.read_bytes()
        assert not [n for n in needles if n in data], path
    assert canary not in " ".join(seen_texts)
    assert canary not in caplog.text and not [r for r in caplog.records if canary in r.getMessage()
                                              or canary in str(r.args or "") or canary in str(r.exc_info)]
    assert screen.keyEdit.text() == ""


# ---- the expiry date --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("typed, words", [
    ("2026-12-02", "12 days left"), ("2026-11-21", "1 day left"), ("2026-11-20", "Expires today"),
    ("2026-11-17", "Expired 3 days ago"), ("2026-11-19", "Expired 1 day ago"), ("2027-11-20", "365 days left"),
    ("", "No date set"), ("soon", "Use the form YYYY-MM-DD"), ("2026-02-30", "Use the form YYYY-MM-DD"),
])
def test_the_days_left_are_worked_out_from_today(make, typed, words):
    screen = make("")
    screen.expiryEdit.setText(typed)
    assert text_of(screen, "expiryDays") == words


def test_the_days_left_use_the_clock_it_is_given(make):
    screen = make("KEYS_EXPIRE_ON=2026-11-30\n", today=lambda: date(2026, 11, 29))
    assert text_of(screen, "expiryDays") == "1 day left"


# ---- the backup address and Test ------------------------------------------------------------------------------------

HTTPS = "https://github.com/someone/transcripts.git"
BACKUP_PATH = "/repos/someone/transcripts"


@pytest.mark.parametrize("answer, ls_remote, words", [
    (response(404, NOT_FOUND), Result(0, "abc\tHEAD\n", ""), "Private repository. Backups go here."),
    (response(200, {"private": False}), None, "This repository is public, so nothing is pushed to it. Make it private first."),
    (response(404, NOT_FOUND), Result(128, "", "fatal"), "Could not tell if it is private. Check the internet connection and try again."),
    (net.NetError("The connection to the server failed."), None,
     "Could not tell if it is private. Check the internet connection and try again."),
])
def test_test_says_whether_the_backup_repository_is_private(make, qtbot, github, answer, ls_remote, words, tmp_path):
    calls = []

    def git_(cmd, **kwargs):
        calls.append(cmd)
        return ls_remote

    github.routes[("GET", BACKUP_PATH)] = answer
    folder = tmp_path / "the-transcripts"
    folder.mkdir()  # the test is made in the transcripts repo, which has to be there
    screen = make(f"TRANSCRIPTS_PATH={folder}\n", git=git_)
    screen.backupEdit.setText(HTTPS)
    screen.backupTest.click()
    assert text_of(screen, "backupResult") == "Checking…" and not screen.backupTest.isEnabled()
    settle(qtbot, screen)
    assert text_of(screen, "backupResult") == words and screen.backupTest.isEnabled()
    assert github.calls == [("GET", BACKUP_PATH, None, None)]  # the address on screen, no key


def test_test_on_an_address_that_is_not_github_or_empty_makes_no_call(make, qtbot, github):
    screen = make("")
    screen.backupEdit.setText(r"C:\somewhere\remote.git")
    screen.backupTest.click()
    settle(qtbot, screen)
    assert text_of(screen, "backupResult") == ("That is not a GitHub address. Use https://github.com/owner/name or "
                                               "git@github.com:owner/name.git.")
    screen.backupEdit.setText("")
    screen.backupTest.click()
    settle(qtbot, screen)
    assert text_of(screen, "backupResult") == "No backup address, so nothing is pushed."
    assert github.calls == []


def test_changing_the_address_clears_the_old_test_result(make, qtbot, github, tmp_path):
    github.routes[("GET", BACKUP_PATH)] = response(200, {"private": False})
    (tmp_path / "t").mkdir()  # the repo the test is made in has to be there
    screen = make(f"TRANSCRIPTS_PATH={tmp_path / 't'}\n")
    screen.backupEdit.setText(HTTPS)
    screen.backupTest.click()
    settle(qtbot, screen)
    assert "public" in text_of(screen, "backupResult")
    screen.backupEdit.setText(HTTPS + "x")
    assert text_of(screen, "backupResult") == ""


def test_a_test_result_for_an_address_that_was_edited_meanwhile_is_not_shown(make, qtbot, github, tmp_path):
    github.routes[("GET", BACKUP_PATH)] = response(200, {"private": False})
    github.block = threading.Event()
    (tmp_path / "t").mkdir()  # the repo the test is made in has to be there
    screen = make(f"TRANSCRIPTS_PATH={tmp_path / 't'}\n")
    screen.backupEdit.setText(HTTPS)
    screen.backupTest.click()
    assert github.entered.wait(5)
    screen.backupEdit.setText("https://github.com/someone/replacement.git")  # edited while the test is out
    github.block.set()
    settle(qtbot, screen)
    assert text_of(screen, "backupResult") == "" and not screen.backupResult.isVisible()  # about the old address: dropped
    assert screen.backupTest.isEnabled()
    github.block = None
    github.routes[("GET", "/repos/someone/replacement")] = response(404, NOT_FOUND)
    screen.backupTest.click()  # and a test of the new address shows its own answer
    settle(qtbot, screen)
    assert text_of(screen, "backupResult").startswith("Could not tell")


def test_the_backup_probe_runs_in_the_transcripts_repo(make, qtbot, github, tmp_path):
    repo = tmp_path / "my-transcripts"
    repo.mkdir()
    calls = []
    github.routes[("GET", BACKUP_PATH)] = response(404, NOT_FOUND)
    screen = make(f"TRANSCRIPTS_PATH={repo}\n", git=lambda cmd, **kwargs: calls.append(kwargs.get("cwd")) or Result(0, "", ""))
    screen.backupEdit.setText(HTTPS)
    screen.backupTest.click()
    settle(qtbot, screen)
    assert calls == [repo] and text_of(screen, "backupResult") == "Private repository. Backups go here."


def test_the_backup_test_uses_the_folder_the_worker_uses_not_the_one_just_saved(make, qtbot, github, tmp_path):
    """Review finding R2-4: after a Save of another folder the worker still files into the old one until the next start,
    so Test probes there (the folder the app is working in), and reports about that repository."""
    active, saved = tmp_path / "active", tmp_path / "saved-for-next-start"
    active.mkdir()
    saved.mkdir()
    calls = []
    github.routes[("GET", BACKUP_PATH)] = response(404, NOT_FOUND)
    screen = make(f"TRANSCRIPTS_PATH={saved}\n", active_folder=active,
                  git=lambda cmd, **kwargs: calls.append(kwargs.get("cwd")) or Result(0, "", ""))
    screen.backupEdit.setText(HTTPS)
    screen.backupTest.click()
    settle(qtbot, screen)
    assert calls == [active]


def test_the_backup_test_never_falls_back_to_the_working_folder_for_a_missing_repo(make, qtbot, github, tmp_path):
    missing = tmp_path / "gone"
    calls = []
    github.routes[("GET", BACKUP_PATH)] = response(404, NOT_FOUND)
    screen = make(f"TRANSCRIPTS_PATH={missing}\n",
                  git=lambda cmd, **kwargs: calls.append(kwargs.get("cwd")) or Result(0, "", ""))
    screen.backupEdit.setText(HTTPS)
    screen.backupTest.click()
    settle(qtbot, screen)
    assert calls == []  # git was never run with some other folder's configuration
    assert text_of(screen, "backupResult") == ("Could not tell if it is private. Check the internet connection and try "
                                               "again.")


def test_the_backup_test_looks_at_the_folder_off_the_window_thread(make, qtbot, github, tmp_path, monkeypatch):
    folder = tmp_path / "t"
    folder.mkdir()
    github.routes[("GET", BACKUP_PATH)] = response(404, NOT_FOUND)
    main = threading.get_ident()
    seen = []
    real = Path.is_dir

    def watched(self):
        if self == folder:
            seen.append(threading.get_ident())
        return real(self)

    screen = make(f"TRANSCRIPTS_PATH={folder}\n", git=lambda cmd, **kwargs: Result(0, "", ""))
    monkeypatch.setattr(Path, "is_dir", watched)
    screen.backupEdit.setText(HTTPS)
    screen.backupTest.click()
    settle(qtbot, screen)
    assert seen and main not in seen  # looked at, but on the background thread


# ---- what Save tells the running worker ----------------------------------------------------------------------------

def test_save_tells_the_worker_what_it_wrote(make, home, bg):
    told = []
    screen = make("# mine\n", on_saved=told.append)
    screen.backupEdit.setText(HTTPS)
    screen.wordEdit.setText("Obsidian")
    screen.wordAdd.click()
    screen.themeChoice.setCurrentText("Light")
    screen.saveButton.click()
    # the words and the theme at once; a GitHub address once it has been connected as the library's origin (Task 21f), which
    # is a job on the background thread
    assert told[0] == {"TRANSCRIPTS_REMOTE": "", "THEME": "Light",
                       "WORD_LIST": "Obsidian."}  # the old address goes at once
    assert bg.submit(lambda: None).wait(10)
    assert told == [told[0], {"TRANSCRIPTS_REMOTE": HTTPS}]
    assert "Saved." in screen.left[0] and "next time" not in screen.left[0]  # words and the address apply at once


def test_a_cleared_backup_address_is_told_as_an_empty_address(make):
    told = []
    screen = make(f"TRANSCRIPTS_REMOTE={HTTPS}\n", on_saved=told.append)
    screen.backupEdit.setText("")
    screen.saveButton.click()
    assert told == [{"TRANSCRIPTS_REMOTE": ""}]


def test_a_new_backup_address_is_not_told_to_a_worker_in_another_folder_than_the_saved_one(make, home, tmp_path, bg):
    """Review finding 11 (Task 16c): while the saved folder and the folder the running worker files into are not the same
    (a folder saved for the next start, or changed in this very Save), the address belongs to the saved folder's library.
    Telling it to the worker would send the active library's history to a destination approved for another. The address is
    still written for the next start; the words are still told; a control with one folder shows the address is told then."""
    active, saved, other = tmp_path / "active", tmp_path / "saved-for-next-start", tmp_path / "other"
    for folder in (active, saved, other):
        folder.mkdir()

    # 1. A folder saved earlier, the worker still in the old one: the address is written, not told.
    told = []
    screen = make(f"TRANSCRIPTS_PATH={saved}\n", active_folder=active, on_saved=told.append)
    screen.backupEdit.setText(HTTPS)
    screen.wordEdit.setText("Obsidian")
    screen.wordAdd.click()
    screen.saveButton.click()
    assert f"TRANSCRIPTS_REMOTE={HTTPS}" in read_file(home)  # kept for the next start
    assert len(told) == 1 and "WORD_LIST" in told[0]  # the call was made, and it carried the words
    assert "TRANSCRIPTS_REMOTE" not in told[0]
    assert "next time Transcript Shelf opens" in screen.left[0]  # and the screen says the address waits for the next start

    # 2. The folder changed in this same Save, to one that is not the worker's.
    told = []
    screen = make(f"TRANSCRIPTS_PATH={active}\n", active_folder=active, on_saved=told.append)
    screen.transcriptsEdit.setText(str(other))
    screen.backupEdit.setText(HTTPS)
    screen.saveButton.click()
    assert f"TRANSCRIPTS_REMOTE={HTTPS}" in read_file(home)
    assert told == [{"TRANSCRIPTS_PATH": str(other)}]  # the call was made with the other change, and held no address
    assert screen.left[0] == ("Saved. The folder, inbox, expiry date and backup address are used the next time "
                              "Transcript Shelf opens.")  # the reply says the address waits too

    # 3. Control: the saved folder is the worker's own folder, so the address is told.
    told = []
    screen = make(f"TRANSCRIPTS_PATH={active}\n", active_folder=active, on_saved=told.append)
    screen.backupEdit.setText(HTTPS)
    screen.saveButton.click()
    assert bg.submit(lambda: None).wait(10)  # (the address is told after its connection, a job on the background thread)
    assert told == [{"TRANSCRIPTS_REMOTE": ""}, {"TRANSCRIPTS_REMOTE": HTTPS}]


def test_the_saved_folder_is_worked_out_the_way_the_settings_loader_does_it(make, home, tmp_path, monkeypatch, bg):
    """Review L1: a relative TRANSCRIPTS_PATH is read from the working folder (the loader's own rule), so the same folder
    typed relative is the worker's folder and the address is told; a %VARIABLE% is not expanded by the loader, so it is a
    folder of its own under the working folder, never the worker's, and the address is held back. (An expanding rule here
    would see the two as one and send one library's history to an address chosen for another.)"""
    folder = home / "notes" / "mine"
    folder.mkdir(parents=True)
    told = []
    screen = make("", active_folder=folder, on_saved=told.append)
    screen.transcriptsEdit.setText(r"notes\mine")
    screen.backupEdit.setText(HTTPS)
    screen.saveButton.click()
    assert bg.submit(lambda: None).wait(10)
    assert told == [{"TRANSCRIPTS_PATH": r"notes\mine", "TRANSCRIPTS_REMOTE": ""},
                    {"TRANSCRIPTS_REMOTE": HTTPS}]  # one folder, written two ways

    monkeypatch.setenv("TESTROOT", str(tmp_path))
    (tmp_path / "x").mkdir()
    told = []
    screen = make("", active_folder=tmp_path / "x", on_saved=told.append)
    screen.transcriptsEdit.setText(r"%TESTROOT%\x")
    screen.backupEdit.setText(HTTPS)
    screen.saveButton.click()
    assert told == [{"TRANSCRIPTS_PATH": r"%TESTROOT%\x"}]
    assert f"TRANSCRIPTS_REMOTE={HTTPS}" in read_file(home)


def test_a_cleared_backup_address_is_still_told_when_the_folders_differ(make, tmp_path):
    """Clearing only stops sending, so it never discloses anything and always reaches the worker."""
    active, saved = tmp_path / "active", tmp_path / "saved"
    active.mkdir()
    saved.mkdir()
    told = []
    screen = make(f"TRANSCRIPTS_PATH={saved}\nTRANSCRIPTS_REMOTE={HTTPS}\n", active_folder=active, on_saved=told.append)
    screen.backupEdit.setText("")
    screen.saveButton.click()
    assert told == [{"TRANSCRIPTS_REMOTE": ""}]


def test_nothing_is_told_when_nothing_could_be_saved(make, home, monkeypatch):
    told = []
    screen = make("# mine\n", on_saved=told.append)
    screen.inboxEdit.setText("nonsense")
    screen.saveButton.click()
    assert told == []

    def broken(source, target):
        raise PermissionError(13, "denied")

    screen.inboxEdit.setText("someone/inbox")
    monkeypatch.setattr("transcript_shelf.settings.os.replace", broken)
    screen.saveButton.click()
    assert told == [] and screen.left == []


def test_only_the_folder_the_inbox_and_the_expiry_wait_for_the_next_start(make):
    screen = make("")
    screen.expiryEdit.setText("2027-01-01")
    screen.saveButton.click()
    assert screen.left[0] == "Saved. The folder, inbox and expiry date are used the next time Transcript Shelf opens."
    screen = make("")
    screen.transcriptsEdit.setText(r"E:\elsewhere")
    screen.saveButton.click()
    assert "next time Transcript Shelf opens" in screen.left[0]


@pytest.mark.parametrize("separator", ["\u2028", "\x85"])
def test_a_pasted_line_separator_in_a_value_saves_a_file_the_next_start_reads(make, home, tmp_path, separator):
    screen = make("# mine\n")
    screen.transcriptsEdit.setText(f"D:\\notes{separator}more")
    screen.wordEdit.setText(f"Claude{separator}Code")
    screen.wordAdd.click()
    screen.saveButton.click()
    saved = load_settings(home, {"USERPROFILE": str(tmp_path / "profile")})  # no SettingsError: still one line each
    assert saved.transcripts == Path(f"D:\\notes{separator}more") and saved.word_list.endswith(f"Claude{separator}Code.")


# ---- the programs found -----------------------------------------------------------------------------------------------

def test_programs_found_are_listed_after_a_check_on_the_background_thread(make, qtbot, home, tmp_path):
    main = threading.get_ident()
    asked_on = []
    table = dict(PROGRAMS_OK)

    def which(name):
        asked_on.append(threading.get_ident())
        return table.get(name)

    settings = load_settings(home, {"USERPROFILE": str(tmp_path / "profile")})
    screen = make("", which=which)
    settle(qtbot, screen)
    assert asked_on and main not in asked_on
    where = {name: row[1].text() for name, row in screen.program_rows.items()}
    assert list(where) == ["FFmpeg", "FFprobe", "yt-dlp", "Git", "Deno", "Speech engine"]
    assert where["FFmpeg"] == PROGRAMS_OK["ffmpeg"] and where["Git"] == PROGRAMS_OK["git"]
    assert where["yt-dlp"] == "Not found" and where["Speech engine"] == "Not found"  # nothing in this home
    assert screen.program_rows["Deno"][0].text() == "Deno (optional)" and screen.program_rows["Git"][0].text() == "Git"
    assert settings.engine == home / "engine"


def test_a_long_program_path_stays_on_one_line_with_the_whole_path_in_its_tip(make, qtbot):
    # A path with no spaces cannot wrap: it ran past the panel's edge and was cut mid-letter (Task 12, against the
    # approved Settings drawing, which ends a long path with "...").
    long_path = ("C:\\Users\\MU-person\\AppData\\Local\\Microsoft\\WinGet\\Packages\\"
                 "Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\\ffmpeg-8.0-full_build\\bin\\ffmpeg.EXE")
    table = dict(PROGRAMS_OK, ffmpeg=long_path)
    screen = make("", which=lambda name: table.get(name))
    screen.resize(900, 700)
    screen.show()
    qtbot.waitExposed(screen)
    settle(qtbot, screen)
    long_row, short_row = screen.program_rows["FFmpeg"][1], screen.program_rows["Git"][1]
    assert long_row.text() == long_path  # the whole path is still the label's text (and what a screen reader reads)
    assert long_row.height() == short_row.height()  # one line, like a short path
    assert long_row.minimumSizeHint().width() == 0  # it never asks for more width than the panel has
    assert long_row.fontMetrics().horizontalAdvance(long_path) > long_row.width()  # so this one is cut, with "..."
    assert long_path in long_row.toolTip() and PROGRAMS_OK["git"] in short_row.toolTip()


def test_check_again_runs_the_checks_once_more(make, qtbot):
    table = dict(PROGRAMS_OK)
    screen = make("", which=lambda name: table.get(name))
    settle(qtbot, screen)
    assert screen.program_rows["Git"][1].text() == PROGRAMS_OK["git"]
    del table["git"]
    screen.programsCheck.click()
    assert screen.program_rows["Git"][1].text() == "Checking…" and not screen.programsCheck.isEnabled()
    settle(qtbot, screen)
    assert screen.program_rows["Git"][1].text() == "Not found" and screen.programsCheck.isEnabled()


def test_the_programs_list_is_read_only(make, qtbot):
    screen = make("")
    settle(qtbot, screen)
    group = screen.sections["programs"]
    assert not group.findChildren(QLineEdit)  # nothing to edit: the locations are changed only in the file


# ---- the version ----------------------------------------------------------------------------------------------------

def release(tag):
    return {("GET", net.RELEASES_PATH): response(200, {"tag_name": tag})}


@pytest.mark.parametrize("routes, words", [
    (release("v0.4.0"), "A newer version is out: v0.4.0."),
    (release("v0.3.0"), "You have the newest version."),
    (release("v0.1.0"), "This version is newer than the newest release."),
    ({("GET", net.RELEASES_PATH): response(404, NOT_FOUND)}, "No releases published yet."),
    (release("nightly"), "The newest release has a name this version cannot read."),
    ({("GET", net.RELEASES_PATH): net.NetError("The connection to the server failed.")},
     "Could not check: No internet connection."),
    ({("GET", net.RELEASES_PATH): response(500)}, "Could not check right now. Try again later."),
])
def test_version_check_says_what_it_found(make, qtbot, routes, words):
    github = FakeGitHub(routes)
    screen = make("", github=github)
    screen.versionCheck.click()
    assert text_of(screen, "versionResult") == "Checking…" and not screen.versionCheck.isEnabled()
    settle(qtbot, screen)
    assert text_of(screen, "versionResult") == words and screen.versionCheck.isEnabled()
    assert github.calls == [("GET", net.RELEASES_PATH, None, None)]  # no key


def test_the_download_page_button_shows_only_when_a_newer_version_is_out(make, qtbot):
    github = FakeGitHub(release("v0.4.0"))
    screen = make("", github=github)
    button = screen.versionDownload
    assert button.text() == "Open the download page" and not button.isVisible()  # nothing checked yet
    shown = []
    for routes, expected in [
        (release("v0.4.0"), True),
        (release("v0.3.0"), False),
        (release("v0.4.0"), True),
        (release("v0.1.0"), False),
        (release("v0.4.0"), True),
        ({("GET", net.RELEASES_PATH): response(404, NOT_FOUND)}, False),
        (release("v0.4.0"), True),
        (release("nightly"), False),
        (release("v0.4.0"), True),
        ({("GET", net.RELEASES_PATH): net.NetError("The connection to the server failed.")}, False),
        (release("v0.4.0"), True),
        ({("GET", net.RELEASES_PATH): response(500)}, False),
    ]:
        github.routes = dict(routes)
        screen.versionCheck.click()
        assert not button.isVisible()  # while checking, whatever the last answer was
        settle(qtbot, screen)
        assert button.isVisible() is expected, routes
        shown.append(expected)
    assert shown.count(True) == 6 and shown.count(False) == 6  # the comparison saw both states


def test_the_download_page_button_names_its_purpose_and_is_reached_by_keyboard(make):
    screen = make("")
    assert screen.versionDownload.accessibleName() == "Open the download page for the newer version in your browser"
    assert screen.versionDownload.focusPolicy() == Qt.FocusPolicy.StrongFocus


def test_the_screen_says_how_each_part_stays_current(make):
    screen = make("")
    words = text_of(screen, "staysCurrent")
    for part in ("yt-dlp", "speech engine", "FFmpeg", "Git", "Deno"):
        assert part in words
    assert "each start" in words or "every start" in words


# ---- the screen goes away cleanly ------------------------------------------------------------------------------------

@pytest.fixture
def held_programs():
    """A programs check that waits until the test lets it go, so a screen can be left with a check still out."""
    gate = threading.Event()
    table = dict(PROGRAMS_OK)

    def which(name):
        gate.wait(5)
        return table.get(name)

    yield which, gate
    gate.set()


def test_a_screen_left_with_a_check_out_is_freed_at_once_not_by_the_garbage_collector(make, held_programs):
    # Qt objects are freed on the window's thread at a moment Qt expects. A screen caught in a reference cycle (its own
    # answers-to-come holding it) is freed by Python's garbage collector instead, whenever and on whichever thread that
    # happens to run: once, inside Qt's own event handling, the test run died with "Fatal Python error: Aborted".
    which, _ = held_programs
    gc.disable()
    try:
        screen = make(which=which)
        busy = screen.busy()
        gone = weakref.ref(screen)
        del screen
        freed = gone() is None
    finally:
        gc.enable()
    assert busy and freed


def test_closing_the_screen_stops_its_timer_and_drops_the_checks_still_out(make, qtbot, bg, held_programs):
    which, gate = held_programs
    screen = make(which=which)
    assert screen.busy()
    screen.close()
    assert not screen.busy() and not screen._timer.isActive()
    gate.set()
    assert bg.submit(lambda: None).wait(5)  # one job at a time, in order: the held check has finished by now
    qtbot.wait(50)
    assert not screen.programsCheck.isEnabled()  # its answer was dropped, not shown on a screen that is going


# ---- the window: the screen in place of the board, and the line keeps running ---------------------------------------

@pytest.fixture
def window_for(qtbot, tmp_path, home, bg, github, asks, which):
    def build(text="", github_=None, **screen_options):
        write_file(home, text)
        made = []

        def screen_factory():
            settings = load_settings(home, {"USERPROFILE": str(tmp_path / "profile")})
            options = dict(submit=bg.submit, github=github_ or github, git=lambda *a, **k: Result(128, "", ""),
                           which=which, today=lambda: TODAY, ask_unsaved=asks.ask_unsaved, ask_replace=asks.ask_replace,
                           choose_folder=lambda parent, start: "", poll_ms=10)
            options.update(screen_options)
            screen = SettingsScreen(home, settings, **options)
            made.append(screen)
            return screen

        box = ProgressBox()
        window = MainWindow(FakeLine(), box, [], False, lambda target: None, home, tmp_path / "transcripts",
                            poll_ms=20, settings_screen=screen_factory)
        qtbot.addWidget(window)
        window.show()
        window.made = made
        window.box = box
        return window

    return build


def test_the_gear_is_on_the_top_row_and_opens_settings_in_place_of_the_board(window_for, qtbot):
    window = window_for()
    gear = child(window, QPushButton, "gearButton")
    assert gear.isVisible() and gear.accessibleName() == "Settings"
    heading = child(window, QFrame, "heading")
    assert gear.parent() is heading and heading.layout().indexOf(gear) == heading.layout().count() - 1
    assert window.addBox.isVisible() and window.nowPanel.isVisible()
    gear.click()
    screen = window.made[0]
    assert screen.isVisible() and not window.addBox.isVisible() and not window.nowPanel.isVisible()
    screen.backButton.click()
    assert not screen.isVisible() and window.addBox.isVisible() and window.nowPanel.isVisible()
    gear.click()  # and again: a fresh screen each time
    assert len(window.made) == 2 and window.made[1].isVisible()


def test_a_second_press_of_the_gear_does_not_open_a_second_screen(window_for):
    window = window_for()
    gear = child(window, QPushButton, "gearButton")
    gear.click()
    gear.click()
    assert len(window.made) == 1


def test_leaving_settings_closes_the_screen_so_it_stops_polling_and_drops_its_checks(window_for, held_programs):
    which, _ = held_programs
    window = window_for(which=which)
    child(window, QPushButton, "gearButton").click()
    screen = window.made[0]
    assert screen.busy() and screen._timer.isActive()
    screen.backButton.click()
    assert not screen.busy() and not screen._timer.isActive()


def test_no_gear_without_a_way_to_make_the_screen(qtbot, tmp_path):
    window = MainWindow(FakeLine(), ProgressBox(), [], False, lambda t: None, tmp_path, tmp_path)
    qtbot.addWidget(window)
    window.show()
    assert not child(window, QPushButton, "gearButton").isVisible()


def test_a_file_that_cannot_be_read_does_not_open_the_screen(qtbot, tmp_path):
    window = MainWindow(FakeLine(), ProgressBox(), [], False, lambda t: None, tmp_path, tmp_path, poll_ms=20,
                        settings_screen=lambda: None)
    qtbot.addWidget(window)
    window.show()
    child(window, QPushButton, "gearButton").click()
    assert window.addBox.isVisible()
    assert window.replyLine.text() == "› Settings could not be opened: fix the problem in the notice first."


def test_saving_returns_to_the_board_with_the_words_on_the_reply_line(window_for):
    window = window_for("")
    child(window, QPushButton, "gearButton").click()
    screen = window.made[0]
    screen.themeChoice.setCurrentText("Light")
    screen.saveButton.click()
    assert window.addBox.isVisible() and not screen.isVisible()
    assert window.replyLine.text().startswith("› Saved")


def test_slow_github_never_blocks_the_window(window_for, qtbot, github, canary):
    """A key check whose answer takes the full 20 seconds leaves the window's own timer running: it keeps drawing what
    the worker leaves, and the screen stays usable."""
    slow = FakeGitHub({("GET", INBOX_PATH): response(200, {"private": True}), ("GET", ISSUES_PATH): response(200, [])})
    slow.block = threading.Event()
    window = window_for("INBOX_REPO=someone/inbox\n", github_=slow)
    polls = []
    real = window._poll
    window._poll = lambda: (polls.append(time.monotonic()), real())[1]
    window._timer.timeout.disconnect()
    window._timer.timeout.connect(window._poll)
    child(window, QPushButton, "gearButton").click()
    screen = window.made[0]
    type_key(screen, canary)
    screen.keyCheck.click()
    assert slow.entered.wait(5)
    mark = len(polls)
    started = time.monotonic()
    window.box.say("A message from the worker while Settings is open.")
    qtbot.waitUntil(lambda: len(polls) >= mark + 5, timeout=3000)  # the window's timer went on ticking
    assert time.monotonic() - started < 3  # nowhere near the 20 seconds the answer takes
    assert text_of(screen, "keyResult") == "Checking…" and not screen.keyCheck.isEnabled()
    screen.expiryEdit.setText("2027-01-01")  # and the screen answers to the person meanwhile
    assert screen.has_changes()
    qtbot.waitUntil(lambda: window.replyLine.text() == "› A message from the worker while Settings is open.",
                    timeout=3000)
    slow.block.set()
    settle(qtbot, screen)
    assert text_of(screen, "keyResult") == "Laptop key can read the inbox" and credential.load() == canary
    assert threading.get_ident() not in slow.thread_ids  # the call was never made on the window's thread


def test_closing_the_window_with_unsaved_settings_asks_first(window_for, asks):
    window = window_for("")
    child(window, QPushButton, "gearButton").click()
    screen = window.made[0]
    screen.themeChoice.setCurrentText("Light")
    asks.unsaved = ["cancel"]
    window.close()
    assert asks.unsaved_asked == 1 and window.isVisible()
    asks.unsaved = ["discard"]
    quit_asked = []
    window._quit_app = lambda: quit_asked.append(True)
    window.close()
    assert asks.unsaved_asked == 2 and quit_asked == [True]


def test_closing_the_window_with_nothing_unsaved_asks_nothing(window_for, asks):
    window = window_for("")
    child(window, QPushButton, "gearButton").click()
    window._quit_app = lambda: None
    window.close()
    assert asks.unsaved_asked == 0


def test_the_minimum_width_of_the_window_still_holds_with_settings_open(window_for):
    window = window_for("")
    child(window, QPushButton, "gearButton").click()
    assert window.centralWidget().minimumSizeHint().width() <= window.minimumWidth()


def test_the_help_notice_buttons_still_open_the_settings_file(window_for):
    opened = []
    window = window_for("")
    window._open_settings_file = opened.append
    window._open_outside = lambda target: pytest.fail("settings.env never goes through the notes opener")
    window._notice_action(Notice("ERROR", "check:x", "t"), "open_settings")
    assert opened == [window._home / "settings.env"]


def test_the_settings_file_opens_in_notepad_by_its_full_path(tmp_path, monkeypatch):
    """The notes opener refuses settings.env (seen in the Task 19 live check: the button never worked), so the file goes to
    Windows' own Notepad, named by its full path, and nothing else is opened that way."""
    from conftest import REAL_OPEN_SETTINGS_FILE

    from transcript_shelf import opener, proc

    monkeypatch.setattr(proc, "open_settings_file", REAL_OPEN_SETTINGS_FILE)  # the real one; Notepad itself is recorded
    settings = tmp_path / "settings.env"
    settings.write_text("TRANSCRIPTS_PATH=x\n", encoding="utf-8")
    assert opener.allowed(settings) is False  # why it cannot go through open_outside
    started = []
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setattr(proc, "start_outside", started.append)
    proc.open_settings_file(settings)
    assert started == [[r"C:\Windows\System32\notepad.exe", str(settings)]]
    other = tmp_path / "other.env"
    other.write_text("x", encoding="utf-8")
    for refused in (other, tmp_path / "missing" / "settings.env", Path("settings.env")):
        with pytest.raises(ValueError):
            proc.open_settings_file(refused)
    assert len(started) == 1


def test_a_settings_file_that_cannot_be_opened_says_so(window_for):
    window = window_for("")

    def refuse(path):
        raise OSError("Notepad would not start")

    window._open_settings_file = refuse
    window._notice_action(Notice("ERROR", "check:x", "t"), "open_settings")
    assert window.replyLine.text() == "› The settings file could not be opened."


# ---- Task 22, half 1: folder mode in Settings -------------------------------------------------------------------------

def test_folder_mode_backup_controls_hidden(make, qtbot, home):
    from transcript_shelf.settings import file_stamp

    library = make("")
    assert library.sections["backup"].isVisible() and library.backupEdit.isVisible() and library.backupTest.isVisible()
    assert "git repository" in text_of(library, "transcriptsNote")
    screen = make("KEEP_AS=folder\nTRANSCRIPTS_REMOTE=https://github.com/someone/t.git\n")
    group = screen.sections["backup"]
    assert group.isHidden() and not group.isVisible()
    for name in ("backupEdit", "backupTest", "backupResult", "backupNote"):
        assert not screen.findChild(QWidget, name).isVisible(), name
    assert "git repository" not in text_of(screen, "transcriptsNote")  # a folder is not described as a repository
    assert [name for name in screen.sections] == list(SECTIONS)  # the rest of the screen is as it was
    screen.themeChoice.setCurrentText("Light")
    screen.saveButton.click()
    saved = read_file(home)
    assert "THEME=Light" in saved and "KEEP_AS=folder" in saved
    assert "TRANSCRIPTS_REMOTE=https://github.com/someone/t.git" in saved  # hidden, not erased
    assert file_stamp(home)


def test_the_git_row_is_optional_in_folder_mode_and_says_why(make, qtbot):
    table = {k: v for k, v in PROGRAMS_OK.items() if k != "git"}  # Git is not installed
    screen = make("KEEP_AS=folder\n", which=lambda name: table.get(name))
    settle(qtbot, screen)
    name_label, where = screen.program_rows["Git"]
    assert name_label.text() == "Git (optional)"
    assert where.text() == "Not found: needed for a study library"
    assert where.property("kind") != "bad"  # a missing optional program is not drawn as a problem
    library = make("", which=lambda name: table.get(name))
    settle(qtbot, library)
    assert library.program_rows["Git"][0].text() == "Git" and library.program_rows["Git"][1].text() == "Not found"
    assert library.program_rows["Git"][1].property("kind") == "bad"


def test_the_git_row_in_folder_mode_still_shows_where_git_is_when_it_is_found(make, qtbot):
    screen = make("KEEP_AS=folder\n")
    settle(qtbot, screen)
    assert screen.program_rows["Git"][1].text() == PROGRAMS_OK["git"]


def test_explicit_path_kept_through_settings_save(make, home, tmp_path):
    """A folder named in the file (as setup writes it) stays through a Save that changes something else, the mode line
    too; and a path that happens to equal the built-in default is kept when it is written."""
    chosen = tmp_path / "Documents" / "Transcripts"
    screen = make(f"KEEP_AS=folder\nTRANSCRIPTS_PATH={chosen}\nENGINE_DEVICE=cpu\n")
    assert screen.transcriptsEdit.text() == str(chosen)
    screen.themeChoice.setCurrentText("Light")
    screen.saveButton.click()
    after = load_settings(home, {"USERPROFILE": str(tmp_path / "profile")})
    assert (after.transcripts, after.keep_as, after.engine_device, after.theme) == (chosen, "folder", "cpu", "Light")
    assert f"TRANSCRIPTS_PATH={chosen}" in read_file(home)
    default = tmp_path / "profile" / "projects" / "transcripts"
    screen = make(f"TRANSCRIPTS_PATH={chosen}\n")
    screen.transcriptsEdit.setText(str(default))  # moved to what the built-in default is, on purpose
    screen.saveButton.click()
    assert f"TRANSCRIPTS_PATH={default}" in read_file(home)  # written down: no later change of the default moves it


# ---- Task 22, half 1: the inbox guard is the window's, shared by every Settings screen (disposition R1-1) ------------

def test_a_key_check_still_out_when_settings_closes_never_stores_a_key(make, qtbot, github, canary):
    credential.save(canary)
    screen = make("INBOX_REPO=someone/inbox\n")
    github.block = threading.Event()
    type_key(screen, canary[::-1])
    screen.keyCheck.click()
    assert github.entered.wait(5)
    screen.close()  # leaving Settings drops the check: its answer must not be stored later either
    github.block.set()
    wait_background(screen)
    assert credential.load() == canary


def wait_background(screen, seconds=5):
    """The key check's job has ended: the one background thread works in order, so a job queued now runs after it."""
    assert screen._submit(lambda: None).wait(seconds)


def test_a_key_checked_for_the_old_inbox_is_not_stored_after_a_reopen_and_a_save_of_another(make, qtbot, github,
                                                                                         canary, home):
    from transcript_shelf.settings_screen import _InboxGuard

    credential.save(canary)
    guard = _InboxGuard("someone/inbox")
    first = make("INBOX_REPO=someone/inbox\n", inbox_guard=guard)
    github.block = threading.Event()
    type_key(first, canary[::-1])
    first.keyCheck.click()
    assert github.entered.wait(5)
    first.close()  # Settings is left with the check still out...
    second = make(None, inbox_guard=guard)  # ...opened again (it reads the file afresh)...
    second.inboxEdit.setText("someone/elsewhere")
    second.saveButton.click()  # ...and another inbox is saved
    assert "INBOX_REPO=someone/elsewhere" in read_file(home)
    github.block.set()
    wait_background(second)
    assert credential.load() == canary  # the key checked for the old inbox was not stored for the new one


def test_a_save_in_one_screen_stops_another_open_screens_key_check(make, qtbot, github, canary):
    from transcript_shelf.settings_screen import _InboxGuard

    credential.save(canary)
    guard = _InboxGuard("someone/inbox")
    first = make("INBOX_REPO=someone/inbox\n", inbox_guard=guard)
    second = make(None, inbox_guard=guard)
    github.block = threading.Event()
    type_key(first, canary[::-1])
    first.keyCheck.click()
    assert github.entered.wait(5)
    second.inboxEdit.setText("someone/elsewhere")
    second.saveButton.click()  # the saved inbox is now another one: the guard is shared, so the first check sees it
    github.block.set()
    settle(qtbot, first)
    assert credential.load() == canary
    assert text_of(first, "keyResult") == ("The inbox name changed while the key was checked, so the key was not kept. "
                                           "Check it again.")


def test_a_key_check_that_nobody_interrupted_is_still_stored(make, qtbot, github, canary):
    from transcript_shelf.settings_screen import _InboxGuard

    guard = _InboxGuard("someone/inbox")
    screen = make("INBOX_REPO=someone/inbox\n", inbox_guard=guard)
    type_key(screen, canary)
    screen.keyCheck.click()
    settle(qtbot, screen)
    assert credential.load() == canary and guard.inbox == "someone/inbox"


def test_a_reopened_screen_reads_the_key_status_afresh(make, qtbot, github, canary):
    first = make("INBOX_REPO=someone/inbox\n")
    assert text_of(first, "keyStatus") == "No laptop key saved yet."
    first.close()
    credential.save(canary)  # a key was stored meanwhile (by a check that finished, or by another screen)
    second = make("INBOX_REPO=someone/inbox\n")
    assert text_of(second, "keyStatus") == "A laptop key is saved on this laptop."


def test_editing_the_inbox_never_waits_for_a_credential_write(make, qtbot, github, canary, monkeypatch):
    """The window thread's edit handler must not wait on a lock held while Credential Manager is slow (finding 5)."""
    release = threading.Event()
    entered = threading.Event()
    real = credential.save

    def slow_save(key):
        entered.set()
        release.wait(10)
        return real(key)

    monkeypatch.setattr(credential, "save", slow_save)
    screen = make("INBOX_REPO=someone/inbox\n")
    type_key(screen, canary)
    screen.keyCheck.click()
    assert entered.wait(5)
    began = time.monotonic()
    screen.inboxEdit.setText("someone/other")  # typing goes on while the credential write is out
    waited = time.monotonic() - began
    release.set()
    settle(qtbot, screen)
    assert waited < 1.0


# ---- Task 22, half 2: the speech engine's device ---------------------------------------------------------------------------

class WritingSwitch(FakeSwitch):
    """The fake switch that, as the real one does at its step 3, writes ENGINE_DEVICE into the settings file."""

    def __call__(self, home, engine, device, reservation, report, *, publish=None, **more):
        result = super().__call__(home, engine, device, reservation, report, publish=publish, **more)
        if result.ok:
            write_values(home, {"ENGINE_DEVICE": device}, file_stamp(home))
        return result


@pytest.fixture
def switching(home):
    """A switcher over a fake switch the test lets go: ``switching.switch`` is the fake, ``switching.switcher`` the real
    ``DeviceSwitcher``, ``switching.gate`` the worker's gate and ``switching.told`` what the worker was told."""
    switch = WritingSwitch()
    told: list[str] = []
    gate = WorkerGate()
    switcher = DeviceSwitcher(home, lambda: home / "engine", gate, told.append, switch=switch)
    return SimpleNamespace(switch=switch, switcher=switcher, gate=gate, told=told)


def until(qtbot, condition):
    qtbot.waitUntil(condition, timeout=5000)


def test_the_device_row_shows_the_device_in_the_settings_and_a_switch_button(make, switching):
    screen = make("", device_switcher=switching.switcher)
    assert text_of(screen, "deviceLabel") == "Speech engine:"
    assert screen.deviceChoice.count() == 2 and screen.deviceChoice.currentText() == "Graphics card"
    assert [screen.deviceChoice.itemText(i) for i in range(2)] == ["Graphics card", "Processor"]
    assert screen.deviceSwitch.text() == "Switch" and screen.deviceSwitch.isEnabled()
    assert screen.deviceSwitch.accessibleName() and screen.deviceChoice.isVisible()
    assert "10-minute video takes about 1 to 4 minutes" in text_of(screen, "deviceNote")
    assert screen.deviceStatus.isHidden()  # no words under the row until there is something to say
    on_cpu = make("ENGINE_DEVICE=cpu\n", device_switcher=switching.switcher)
    assert on_cpu.deviceChoice.currentText() == "Processor"


def test_without_a_switcher_there_is_no_device_row(make):
    screen = make("")
    for name in ("deviceChoice", "deviceSwitch", "deviceLabel", "deviceStatus", "deviceNote"):
        assert screen.findChild(QWidget, name) is None


def test_the_row_is_in_the_programs_group_and_the_sections_are_as_they_were(make, switching):
    screen = make("", device_switcher=switching.switcher)
    assert list(screen.sections) == list(SECTIONS)
    assert screen.deviceChoice in screen.sections["programs"].findChildren(type(screen.deviceChoice))
    assert not screen.sections["programs"].findChildren(QLineEdit)  # still nothing to type in there


def test_switch_runs_off_the_qt_thread_with_its_progress_in_the_row_and_the_controls_off(make, qtbot, switching, home):
    screen = make("", device_switcher=switching.switcher)
    screen.deviceChoice.setCurrentText("Processor")
    screen.deviceSwitch.click()
    assert switching.switch.started.wait(5)
    assert switching.switch.threads[0] != threading.get_ident()  # never the window's thread
    until(qtbot, lambda: "installing the engine's packages" in text_of(screen, "deviceStatus"))
    assert text_of(screen, "deviceStatus") == "Switching to the processor: installing the engine's packages"
    assert not screen.deviceSwitch.isEnabled() and not screen.deviceChoice.isEnabled()  # off while it runs
    assert switching.gate.paused  # the worker is held under the window's reservation
    switching.switch.go.set()
    until(qtbot, lambda: screen.deviceSwitch.isEnabled())
    assert text_of(screen, "deviceStatus") == "The speech engine now runs on the processor."
    assert screen.deviceStatus.property("kind") == "ok" and screen.deviceChoice.isEnabled()
    assert screen.deviceChoice.currentText() == "Processor" and switching.told == ["cpu"] and not switching.gate.paused
    assert load_settings(home, {}).engine_device == "cpu"


def test_a_refused_or_failed_switch_says_why_and_puts_the_choice_back(make, qtbot, switching):
    switching.switch.result = SetupResult(False, "The new engine could not be used, so it was not installed.")
    switching.switch.go.set()
    screen = make("", device_switcher=switching.switcher)
    screen.deviceChoice.setCurrentText("Processor")
    screen.deviceSwitch.click()
    until(qtbot, lambda: screen.deviceSwitch.isEnabled() and screen.deviceStatus.isVisible())
    assert text_of(screen, "deviceStatus") == "The new engine could not be used, so it was not installed."
    assert screen.deviceStatus.property("kind") == "bad"
    assert screen.deviceChoice.currentText() == "Graphics card"  # the engine did not change: the row says what is so
    assert switching.told == []


def test_a_switch_is_refused_while_a_link_runs_and_the_row_says_so(make, qtbot, switching):
    switching.gate.claim(lambda: "a link")
    screen = make("", device_switcher=switching.switcher)
    screen.deviceChoice.setCurrentText("Processor")
    screen.deviceSwitch.click()
    until(qtbot, lambda: screen.deviceSwitch.isEnabled() and screen.deviceStatus.isVisible())
    assert text_of(screen, "deviceStatus") == "A link is being transcribed. Wait for it to finish, then try again."
    assert screen.deviceChoice.currentText() == "Graphics card" and not switching.gate.paused


def test_switching_to_the_device_it_has_changes_nothing(make, switching, home):
    from test_engine_setup import make_engine_for

    make_engine_for(home / "engine", "gpu")
    screen = make("", device_switcher=switching.switcher)
    screen.deviceSwitch.click()  # the choice is the graphics card, which is what it runs on
    assert text_of(screen, "deviceStatus") == "The speech engine already runs on the graphics card."
    assert switching.switch.calls == [] and screen.deviceSwitch.isEnabled()
    import shutil

    shutil.rmtree(home / "engine")
    make_engine_for(home / "engine", "cpu")
    on_cpu = make("ENGINE_DEVICE=cpu\n", device_switcher=switching.switcher)
    on_cpu.deviceSwitch.click()
    assert text_of(on_cpu, "deviceStatus") == "The speech engine already runs on the processor."
    assert switching.switch.calls == []


def test_the_mismatch_notices_repair_is_a_switch_not_a_no_op(make, qtbot, switching, home):
    """Finding 15: the settings say the graphics card, the engine on disk is the processor's (the start check blocks with the
    mismatch notice, which says to switch in Settings). Choosing the graphics card must start the switch."""
    from test_engine_setup import make_engine_for

    from transcript_shelf.engine_setup import engine_problem

    make_engine_for(home / "engine", "cpu")
    screen = make("", device_switcher=switching.switcher)  # no ENGINE_DEVICE line: the graphics card
    assert "set up for the processor, but the settings use the graphics card" in engine_problem(home / "engine", "gpu")
    assert screen.deviceChoice.currentText() == "Graphics card"
    screen.deviceSwitch.click()
    assert switching.switch.started.wait(5)
    assert [call[2] for call in switching.switch.calls] == ["gpu"]  # the switch to the device the settings already name
    assert "already runs" not in text_of(screen, "deviceStatus")
    switching.switch.go.set()
    until(qtbot, lambda: screen.deviceSwitch.isEnabled())
    assert screen.deviceStatus.property("kind") == "ok" and screen.deviceSwitch.isEnabled()


def test_a_switch_that_ends_in_a_bug_is_said_in_plain_words(make, qtbot, switching):
    switching.switch.raise_error = RuntimeError("secret C:\\path")
    switching.switch.go.set()
    screen = make("", device_switcher=switching.switcher)
    screen.deviceChoice.setCurrentText("Processor")
    screen.deviceSwitch.click()
    until(qtbot, lambda: screen.deviceSwitch.isEnabled() and screen.deviceStatus.isVisible())
    assert "secret" not in text_of(screen, "deviceStatus") and screen.deviceStatus.property("kind") == "bad"


def test_the_choice_alone_is_not_an_unsaved_change_and_save_never_writes_the_device(make, home, asks, switching):
    screen = make("THEME=Dark\n", device_switcher=switching.switcher)
    screen.deviceChoice.setCurrentText("Processor")  # chosen, not switched
    assert not screen.has_changes()
    screen.themeChoice.setCurrentText("Light")
    assert screen.save()
    assert "ENGINE_DEVICE" not in read_file(home) and "THEME=Light" in read_file(home)


def test_a_successful_switch_does_not_make_the_next_save_ask_about_a_hand_edit(make, qtbot, switching, home, asks):
    screen = make("THEME=Dark\n", device_switcher=switching.switcher)
    screen.deviceChoice.setCurrentText("Processor")
    screen.deviceSwitch.click()
    switching.switch.go.set()
    until(qtbot, lambda: screen.deviceSwitch.isEnabled() and screen.deviceStatus.isVisible())
    assert "ENGINE_DEVICE=cpu" in read_file(home)  # the switch changed the file under the open screen
    screen.themeChoice.setCurrentText("Light")
    assert screen.save() and asks.replace_asked == 0  # it is the tool's own write, not a hand edit
    assert "ENGINE_DEVICE=cpu" in read_file(home) and "THEME=Light" in read_file(home)
    assert screen.left == ["Saved."]


def test_a_real_hand_edit_is_still_asked_about_after_a_switch(make, qtbot, switching, home, asks):
    screen = make("THEME=Dark\n", device_switcher=switching.switcher)
    screen.deviceChoice.setCurrentText("Processor")
    screen.deviceSwitch.click()
    switching.switch.go.set()
    until(qtbot, lambda: screen.deviceSwitch.isEnabled() and screen.deviceStatus.isVisible())
    write_file(home, read_file(home) + "WORD_LIST=Typed by hand.\n")  # a person edits the file after the switch
    screen.themeChoice.setCurrentText("Light")
    screen.save()
    assert asks.replace_asked == 1


def test_a_screen_closed_mid_switch_hands_the_run_on_and_the_switch_goes_on(make, qtbot, switching):
    screen = make("", device_switcher=switching.switcher)
    assert screen.running_switch() is None
    screen.deviceChoice.setCurrentText("Processor")
    screen.deviceSwitch.click()
    assert switching.switch.started.wait(5)
    run = screen.running_switch()
    assert run is not None and run.device == "cpu" and not run.done
    screen.close()
    switching.switch.go.set()
    until(qtbot, lambda: run.done)
    assert run.result.ok and switching.told == ["cpu"]  # closing the screen did not undo or stop the switch


def test_the_window_says_how_a_switch_ends_when_settings_was_closed_on_it(qtbot, tmp_path, home, switching, which):
    write_file(home, "")

    def factory():
        return SettingsScreen(home, load_settings(home, {"USERPROFILE": str(tmp_path / "profile")}), which=which,
                              today=lambda: TODAY, poll_ms=10, device_switcher=switching.switcher,
                              github=FakeGitHub({}), git=lambda *a, **k: Result(128, "", ""))

    window = MainWindow(FakeLine(), ProgressBox(), [], False, lambda target: None, home, tmp_path / "transcripts",
                        poll_ms=20, settings_screen=factory, device_switcher=switching.switcher,
                        device_of=lambda: "gpu")
    qtbot.addWidget(window)
    window.show()
    child(window, QPushButton, "gearButton").click()
    screen = window.findChild(SettingsScreen)
    screen.deviceChoice.setCurrentText("Processor")
    screen.deviceSwitch.click()
    assert switching.switch.started.wait(5)
    screen.backButton.click()  # leave Settings while the switch is out
    assert window.findChild(SettingsScreen) is None or not window.findChild(SettingsScreen).isVisible()
    until(qtbot, lambda: window.replyLine.text().startswith("› Switching to the processor"))
    switching.switch.go.set()
    until(qtbot, lambda: window.replyLine.text() == "› The speech engine now runs on the processor.")


@pytest.mark.parametrize("width", [400, 460, 900])
def test_the_device_row_fits_every_width(make, qtbot, switching, width):
    screen = make("", device_switcher=switching.switcher)
    screen.resize(width, 800)
    qtbot.wait(30)
    column = screen.findChild(QWidget, "settingsColumn")
    for part in (screen.deviceChoice, screen.deviceSwitch, screen.deviceLabel):
        corner = part.mapTo(column, part.rect().bottomRight()).x()
        assert corner <= column.width(), (part.objectName(), corner, column.width())


def test_the_device_row_texts_are_the_tools_own_words(make, switching):
    screen = make("", device_switcher=switching.switcher)
    texts = every_text(screen)
    for words in ("Speech engine:", "Graphics card", "Processor", "Switch"):
        assert words in texts


# ---- Task 21f (live check L4): a saved backup address becomes the library's origin --------------------------------------

OTHER = "https://github.com/someone/other.invalid.git"
CLEAR = {"TRANSCRIPTS_REMOTE": ""}  # what Save tells the worker at once when the address changes: the old one is taken away


@pytest.fixture
def git_env(tmp_path, monkeypatch):
    """Real git with a global config of the test's own and no system config, so the person's setup never decides a result."""
    config = tmp_path / "gitconfig"
    config.write_text("[init]\n\tdefaultBranch = main\n[core]\n\tautocrlf = false\n\thooksPath = " + (tmp_path / "no-hooks").as_posix()
                      + "\n[commit]\n\tgpgsign = false\n[user]\n\tname = MU-Test\n\temail = mu-test@example.invalid\n",
                      encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def plain_git(folder, *args) -> str:
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True)
    return done.stdout


def push_addresses(folder) -> list[str]:
    return plain_git(folder, "remote", "get-url", "--push", "--all", "origin").split()


def library_at(folder: Path, *, commit_marker: bool = True) -> Path:
    """A library as Make it a study library… leaves it: a repository of its own with the marker (committed unless told not
    to), and no origin."""
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(folder)], check=True, capture_output=True)
    (folder / ".study-transcriber-repo").write_text("study-transcriber library\n", encoding="utf-8")
    if commit_marker:
        plain_git(folder, "add", "--", ".study-transcriber-repo")
        plain_git(folder, "commit", "-q", "-m", "transcripts: start")
        assert subprocess.run(["git", "-C", str(folder), "cat-file", "-e", "HEAD:.study-transcriber-repo"]).returncode == 0
    return folder


@pytest.fixture
def converted(tmp_path, git_env):
    return library_at(tmp_path / "library")


class WatchedGit:
    """Real git, except that ``ls-remote`` (the second half of the privacy check, a network call) answers "nothing there".
    Records each command with the thread it ran on."""

    def __init__(self):
        self.calls: list[tuple[list[str], int]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), threading.get_ident()))
        if "ls-remote" in cmd:
            return Result(0, "", "")
        return run(cmd, **kwargs)

    def words(self, word) -> list[list[str]]:
        return [cmd for cmd, _ in self.calls if word in cmd]


class Told:
    """The worker's side of Save: what it was told and where ``origin`` pointed at that moment."""

    def __init__(self, folder):
        self.folder = folder
        self.log: list[tuple[dict, list[str], int]] = []

    def __call__(self, changes):
        self.log.append((dict(changes), push_addresses(self.folder), threading.get_ident()))

    @property
    def changes(self) -> list[dict]:
        return [changes for changes, _, _ in self.log]

    @property
    def published(self) -> list[dict]:
        """What the worker was told about the address other than taking the old one away."""
        return [changes for changes in self.changes if changes != CLEAR]


def save_address(make, bg, folder, address, *, text=None, git=None, told=None, **options):
    git = git if git is not None else WatchedGit()
    told = told if told is not None else Told(folder)
    screen = make(f"TRANSCRIPTS_PATH={folder}\n" if text is None else text, active_folder=folder, git=git, on_saved=told,
                  **options)
    screen.backupEdit.setText(address)
    screen.saveButton.click()
    assert bg.submit(lambda: None).wait(10)  # one job at a time, in order: this one ends after the connection's
    return screen, git, told


def test_a_private_address_saved_for_a_converted_library_becomes_origin_before_the_worker_is_told(make, bg, converted):
    screen, git, told = save_address(make, bg, converted, HTTPS)
    assert push_addresses(converted) == [HTTPS]
    assert told.changes == [CLEAR, {"TRANSCRIPTS_REMOTE": HTTPS}]  # the old address goes at once, the new one after the job
    assert told.log[0][1] == [] and told.log[1][1] == [HTTPS]  # origin was in place when the address was told: no "no origin"
    assert len(screen.left) == 1 and screen.left[0].startswith("Saved.") and "next time" not in screen.left[0]
    assert f"TRANSCRIPTS_REMOTE={HTTPS}" in read_file(screen._home)


def test_an_origin_that_already_sends_to_the_saved_address_is_left(make, bg, converted):
    plain_git(converted, "remote", "add", "origin", HTTPS)
    _, git, told = save_address(make, bg, converted, HTTPS, text=f"TRANSCRIPTS_PATH={converted}\nTRANSCRIPTS_REMOTE={OTHER}\n")
    assert git.words("add") == [] and git.words("set-url") == [] and push_addresses(converted) == [HTTPS]
    assert told.published == [{"TRANSCRIPTS_REMOTE": HTTPS}]


def test_a_different_origin_is_never_changed_and_the_worker_is_still_told_so_its_notice_stays(make, bg, converted):
    plain_git(converted, "remote", "add", "origin", OTHER)
    _, git, told = save_address(make, bg, converted, HTTPS)
    assert git.words("add") == [] and git.words("set-url") == [] and push_addresses(converted) == [OTHER]
    assert told.published == [{"TRANSCRIPTS_REMOTE": HTTPS}]  # push_backup then says "address", as it did before


def test_an_origin_with_a_second_push_address_that_differs_is_not_changed(make, bg, converted):
    plain_git(converted, "remote", "add", "origin", HTTPS)
    plain_git(converted, "remote", "set-url", "--add", "--push", "origin", HTTPS)
    plain_git(converted, "remote", "set-url", "--add", "--push", "origin", OTHER)
    before = push_addresses(converted)
    _, git, _ = save_address(make, bg, converted, HTTPS)
    assert git.words("add") == [] and git.words("set-url") == [] and push_addresses(converted) == before


@pytest.mark.parametrize("answer", [response(200, {"private": False}), net.NetError("The connection failed."),
                                    response(500, {"message": "busy"})])
def test_an_address_not_shown_private_adds_no_origin_and_the_worker_is_still_told(make, bg, github, converted, answer):
    github.routes[("GET", BACKUP_PATH)] = answer
    _, git, told = save_address(make, bg, converted, HTTPS)
    assert git.words("add") == [] and git.words("set-url") == [] and push_addresses(converted) == []  # origin was only looked at
    assert told.published == [{"TRANSCRIPTS_REMOTE": HTTPS}]


def test_an_address_that_is_not_github_makes_no_git_or_github_call_and_tells_at_once(make, bg, github, converted):
    told = Told(converted)
    git = WatchedGit()
    screen = make(f"TRANSCRIPTS_PATH={converted}\n", active_folder=converted, git=git, on_saved=told)
    screen.backupEdit.setText(r"C:\somewhere\remote.git")
    screen.saveButton.click()
    assert told.changes == [{"TRANSCRIPTS_REMOTE": r"C:\somewhere\remote.git"}]  # told in the Save itself, nothing deferred
    assert bg.submit(lambda: None).wait(10)
    assert git.calls == [] and github.calls == [] and push_addresses(converted) == []


def test_a_cleared_address_removes_nothing_and_is_told_at_once(make, bg, github, converted):
    plain_git(converted, "remote", "add", "origin", HTTPS)
    told = Told(converted)
    git = WatchedGit()
    screen = make(f"TRANSCRIPTS_PATH={converted}\nTRANSCRIPTS_REMOTE={HTTPS}\n", active_folder=converted, git=git, on_saved=told)
    screen.backupEdit.setText("")
    screen.saveButton.click()
    assert told.changes == [{"TRANSCRIPTS_REMOTE": ""}]  # at once, not behind a connection
    assert bg.submit(lambda: None).wait(10)
    assert git.calls == [] and github.calls == [] and push_addresses(converted) == [HTTPS]


def test_folder_mode_makes_no_git_call_when_the_address_is_saved(make, bg, github, converted):
    told = Told(converted)
    git = WatchedGit()
    screen = make(f"KEEP_AS=folder\nTRANSCRIPTS_PATH={converted}\n", active_folder=converted, git=git, on_saved=told)
    screen.backupEdit.setText(HTTPS)
    screen.saveButton.click()
    assert bg.submit(lambda: None).wait(10)
    assert git.calls == [] and github.calls == [] and push_addresses(converted) == []
    assert f"TRANSCRIPTS_REMOTE={HTTPS}" in read_file(screen._home)
    assert told.published == [{"TRANSCRIPTS_REMOTE": HTTPS}]


def test_an_address_held_back_for_the_next_start_connects_nothing_now(make, bg, github, converted, tmp_path):
    active = tmp_path / "active"
    active.mkdir()
    told = Told(converted)
    git = WatchedGit()
    screen = make(f"TRANSCRIPTS_PATH={converted}\n", active_folder=active, git=git, on_saved=told)  # worker files elsewhere
    screen.backupEdit.setText(HTTPS)
    screen.saveButton.click()
    assert bg.submit(lambda: None).wait(10)
    assert git.calls == [] and github.calls == [] and push_addresses(converted) == [] and told.changes == []
    assert "next time Transcript Shelf opens" in screen.left[0]


def test_the_connection_runs_off_the_window_thread(make, bg, github, converted):
    main = threading.get_ident()
    _, git, told = save_address(make, bg, converted, HTTPS)
    assert git.calls and all(thread != main for _, thread in git.calls)
    assert github.thread_ids and main not in github.thread_ids
    assert told.log[0][2] == main and told.log[-1][2] != main  # the old address goes in the Save, the new one from the job


def test_a_folder_that_is_not_a_repository_of_its_own_never_gets_an_origin_in_the_one_above(make, bg, github, tmp_path, git_env):
    parent = tmp_path / "parent"
    inner = parent / "notes"
    inner.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(parent)], check=True, capture_output=True)
    (inner / ".study-transcriber-repo").write_text("x\n", encoding="utf-8")
    _, git, told = save_address(make, bg, inner, HTTPS)
    assert git.words("add") == [] and plain_git(parent, "remote") == "" and plain_git(inner, "remote") == ""
    assert github.calls == [] and told.published == [{"TRANSCRIPTS_REMOTE": HTTPS}]


def test_a_missing_folder_connects_nothing_and_the_worker_is_still_told(make, bg, github, tmp_path):
    missing = tmp_path / "gone"
    git = WatchedGit()
    _, _, told = save_address(make, bg, missing, HTTPS, git=git, told=Told(missing))
    assert git.calls == [] and github.calls == [] and told.published == [{"TRANSCRIPTS_REMOTE": HTTPS}]


def test_git_that_cannot_be_run_still_tells_the_worker(make, bg, github, converted):
    def broken(cmd, **kwargs):
        raise OSError("no git")

    _, _, told = save_address(make, bg, converted, HTTPS, git=broken)
    assert told.published == [{"TRANSCRIPTS_REMOTE": HTTPS}]


def test_an_address_cleared_while_its_connection_is_out_is_neither_connected_nor_told_afterwards(make, bg, github, converted):
    """The connection waits on GitHub; Save is pressed again with the address cleared. The clear is told at once and the first
    connection, when it ends, adds no origin and does not bring the old address back to the worker."""
    github.routes[("GET", BACKUP_PATH)] = response(404, NOT_FOUND)
    github.block = threading.Event()
    told = Told(converted)
    git = WatchedGit()
    first = make(f"TRANSCRIPTS_PATH={converted}\n", active_folder=converted, git=git, on_saved=told)
    first.backupEdit.setText(HTTPS)
    first.saveButton.click()
    assert github.entered.wait(10)
    second = make(None, active_folder=converted, git=git, on_saved=told)  # the file now holds the address
    second.backupEdit.setText("")
    second.saveButton.click()
    assert told.changes == [CLEAR, CLEAR]  # (the first Save took nothing away from an empty worker address, the second clears)
    github.block.set()
    assert bg.submit(lambda: None).wait(10)
    assert told.changes == [CLEAR, CLEAR] and push_addresses(converted) == [] and git.words("add") == []


def test_a_newer_address_is_the_one_connected_when_two_saves_overlap(make, bg, github, converted):
    github.routes[("GET", BACKUP_PATH)] = response(404, NOT_FOUND)
    github.routes[("GET", "/repos/someone/other.invalid")] = response(404, NOT_FOUND)
    github.block = threading.Event()
    told = Told(converted)
    git = WatchedGit()
    first = make(f"TRANSCRIPTS_PATH={converted}\n", active_folder=converted, git=git, on_saved=told)
    first.backupEdit.setText(HTTPS)
    first.saveButton.click()
    assert github.entered.wait(10)
    second = make(None, active_folder=converted, git=git, on_saved=told)
    second.backupEdit.setText(OTHER)
    second.saveButton.click()
    github.block.set()
    assert bg.submit(lambda: None).wait(10)
    assert push_addresses(converted) == [OTHER] and told.published == [{"TRANSCRIPTS_REMOTE": OTHER}]


# ---- Task 21f, review round: the same change, held to what the review found ------------------------------------------------

def test_a_marker_that_was_never_committed_is_not_a_library(make, bg, github, tmp_path, git_env):
    copied = library_at(tmp_path / "copied", commit_marker=False)  # a repository with a copied marker file, never committed
    _, git, told = save_address(make, bg, copied, HTTPS)
    assert git.words("add") == [] and push_addresses(copied) == [] and github.calls == []
    assert told.published == [{"TRANSCRIPTS_REMOTE": HTTPS}]  # the worker is still told, and meets its own notice


def test_saving_a_replacement_takes_the_old_address_from_the_worker_at_once_and_keeps_it_away_while_the_check_is_out(
        make, bg, github, converted):
    github.routes[("GET", BACKUP_PATH)] = response(404, NOT_FOUND)
    github.block = threading.Event()
    told = Told(converted)
    screen = make(f"TRANSCRIPTS_PATH={converted}\nTRANSCRIPTS_REMOTE={OTHER}\n", active_folder=converted, git=WatchedGit(),
                  on_saved=told)
    screen.backupEdit.setText(HTTPS)
    screen.saveButton.click()
    assert github.entered.wait(10)
    assert told.changes == [CLEAR]  # the check is held: the worker has no destination, so no batch can go to the old one
    github.block.set()
    assert bg.submit(lambda: None).wait(10)
    assert told.changes == [CLEAR, {"TRANSCRIPTS_REMOTE": HTTPS}] and push_addresses(converted) == [HTTPS]


def test_the_folder_and_mode_come_from_the_settings_actually_written(make, bg, github, converted, tmp_path, home, asks):
    """A hand edit of the folder, accepted at the replace prompt, stays: the address-only Save belongs to that other folder, so
    nothing is connected here and the worker is not given it."""
    other = tmp_path / "hand-edited"
    other.mkdir()
    told = Told(converted)
    git = WatchedGit()
    screen = make(f"TRANSCRIPTS_PATH={converted}\n", active_folder=converted, git=git, on_saved=told)
    write_file(home, f"TRANSCRIPTS_PATH={other}\n")  # edited by hand while Settings is open
    asks.replace_answers = [True]
    screen.backupEdit.setText(HTTPS)
    screen.saveButton.click()
    assert asks.replace_asked == 1 and f"TRANSCRIPTS_PATH={other}" in read_file(home)
    assert bg.submit(lambda: None).wait(10)
    assert git.calls == [] and github.calls == [] and push_addresses(converted) == [] and told.changes == []
    assert "next time Transcript Shelf opens" in screen.left[0]


def test_a_hand_edited_mode_decides_too(make, bg, github, converted, home, asks):
    told = Told(converted)
    git = WatchedGit()
    screen = make(f"TRANSCRIPTS_PATH={converted}\n", active_folder=converted, git=git, on_saved=told)
    write_file(home, f"KEEP_AS=folder\nTRANSCRIPTS_PATH={converted}\n")  # made a plain folder by hand
    asks.replace_answers = [True]
    screen.backupEdit.setText(HTTPS)
    screen.saveButton.click()
    assert bg.submit(lambda: None).wait(10)
    assert git.calls == [] and github.calls == [] and push_addresses(converted) == []


def test_a_repository_moved_away_during_the_check_gets_nothing_and_the_one_above_is_not_touched(
        make, bg, github, tmp_path, git_env):
    parent = tmp_path / "parent"
    parent.mkdir()
    subprocess.run(["git", "init", "-q", str(parent)], check=True, capture_output=True)
    library = library_at(parent / "library")  # its own repository inside another one
    github.routes[("GET", BACKUP_PATH)] = response(404, NOT_FOUND)
    github.block = threading.Event()
    told = Told(library)
    git = WatchedGit()
    screen = make(f"TRANSCRIPTS_PATH={library}\n", active_folder=library, git=git, on_saved=told)
    screen.backupEdit.setText(HTTPS)
    screen.saveButton.click()
    assert github.entered.wait(10)
    (library / ".git").rename(library / ".git-away")  # while GitHub is being asked
    github.block.set()
    assert bg.submit(lambda: None).wait(10)
    assert plain_git(parent, "remote") == "" and git.words("add") == []
    assert told.published == [{"TRANSCRIPTS_REMOTE": HTTPS}]


def test_the_marker_taken_out_during_the_check_gets_nothing(make, bg, github, converted):
    github.routes[("GET", BACKUP_PATH)] = response(404, NOT_FOUND)
    github.block = threading.Event()
    screen = make(f"TRANSCRIPTS_PATH={converted}\n", active_folder=converted, git=WatchedGit(), on_saved=Told(converted))
    screen.backupEdit.setText(HTTPS)
    screen.saveButton.click()
    assert github.entered.wait(10)
    plain_git(converted, "rm", "-q", "--", ".study-transcriber-repo")
    plain_git(converted, "commit", "-q", "-m", "marker gone")  # the committed marker is gone from HEAD
    github.block.set()
    assert bg.submit(lambda: None).wait(10)
    assert push_addresses(converted) == []


def test_a_publication_and_a_newer_save_cannot_interleave(make, bg, github, converted):
    """The job's check of the Save number and its telling the worker are one step, as the Save's own number and telling are:
    a clear pressed while the address is being published comes after it, never before (where the old address would then win)."""
    inside = threading.Event()
    log = []

    def tell(changes):
        if changes == {"TRANSCRIPTS_REMOTE": HTTPS}:
            inside.set()
            time.sleep(0.4)  # the worker's update takes a while
        log.append(dict(changes))

    first = make(f"TRANSCRIPTS_PATH={converted}\n", active_folder=converted, git=WatchedGit(), on_saved=tell)
    first.backupEdit.setText(HTTPS)
    first.saveButton.click()
    assert inside.wait(10)
    second = make(None, active_folder=converted, git=WatchedGit(), on_saved=tell)
    second.backupEdit.setText("")
    second.saveButton.click()  # waits for the publication to end, then clears
    assert bg.submit(lambda: None).wait(10)
    assert log[-1] == CLEAR and {"TRANSCRIPTS_REMOTE": HTTPS} in log


def test_an_origin_added_for_an_address_that_a_newer_save_replaced_meanwhile_is_taken_back(make, bg, github, converted):
    class Superseded(WatchedGit):
        done = False

        def __call__(self, cmd, **kwargs):
            if "add" in cmd and "remote" in cmd and not self.done:
                self.done = True
                settings_screen._remote_saved()  # another Save of the address lands between the lookup and the add
            return super().__call__(cmd, **kwargs)

    git = Superseded()
    _, _, told = save_address(make, bg, converted, HTTPS, git=git)
    assert git.done and push_addresses(converted) == []  # not left behind for the newer address to meet
    assert told.published == []  # and the stale job did not bring its address back to the worker


def test_an_unknown_answer_is_retried_by_the_next_save_without_editing_the_address(make, bg, github, converted):
    github.routes[("GET", BACKUP_PATH)] = net.NetError("The connection failed.")
    told = Told(converted)
    git = WatchedGit()
    save_address(make, bg, converted, HTTPS, git=git, told=told)
    assert push_addresses(converted) == [] and told.published == [{"TRANSCRIPTS_REMOTE": HTTPS}]
    github.routes[("GET", BACKUP_PATH)] = response(404, NOT_FOUND)  # the connection is back
    second = make(None, active_folder=converted, git=git, on_saved=told)  # the address is saved already: nothing to edit
    second.saveButton.click()
    assert bg.submit(lambda: None).wait(10)
    assert second.left == ["Nothing changed, so nothing was saved."]
    assert push_addresses(converted) == [HTTPS]
    assert told.published == [{"TRANSCRIPTS_REMOTE": HTTPS}, {"TRANSCRIPTS_REMOTE": HTTPS}]  # told again, so the worker looks
    calls = len(github.calls)
    third = make(None, active_folder=converted, git=git, on_saved=told)  # connected now: a Save asks GitHub and the worker nothing
    third.themeChoice.setCurrentText("Light")
    third.saveButton.click()
    assert bg.submit(lambda: None).wait(10)
    assert len(github.calls) == calls  # origin is there already: no question to GitHub
    assert told.published[2:] == [{"THEME": "Light"}]  # and the worker hears only about the theme


def test_an_address_saved_before_this_fix_with_no_origin_is_connected_by_the_next_save(make, bg, github, converted):
    told = Told(converted)
    screen = make(f"TRANSCRIPTS_PATH={converted}\nTRANSCRIPTS_REMOTE={HTTPS}\n", active_folder=converted, git=WatchedGit(),
                  on_saved=told)
    screen.themeChoice.setCurrentText("Light")  # any Save
    screen.saveButton.click()
    assert bg.submit(lambda: None).wait(10)
    assert push_addresses(converted) == [HTTPS] and told.published == [{"THEME": "Light"}, {"TRANSCRIPTS_REMOTE": HTTPS}]


def test_a_retry_never_touches_a_folder_a_held_back_address_or_a_different_origin(make, bg, github, converted, tmp_path):
    git = WatchedGit()
    folder_mode = make(f"KEEP_AS=folder\nTRANSCRIPTS_PATH={converted}\nTRANSCRIPTS_REMOTE={HTTPS}\n", active_folder=converted,
                       git=git, on_saved=Told(converted))
    folder_mode.saveButton.click()
    active = tmp_path / "active"
    active.mkdir()
    held = make(f"TRANSCRIPTS_PATH={converted}\nTRANSCRIPTS_REMOTE={HTTPS}\n", active_folder=active, git=git,
                on_saved=Told(converted))
    held.saveButton.click()
    assert bg.submit(lambda: None).wait(10)
    assert git.calls == [] and github.calls == []
    plain_git(converted, "remote", "add", "origin", OTHER)
    different = make(f"TRANSCRIPTS_PATH={converted}\nTRANSCRIPTS_REMOTE={HTTPS}\n", active_folder=converted, git=git,
                     on_saved=Told(converted))
    different.saveButton.click()
    assert bg.submit(lambda: None).wait(10)
    assert github.calls == [] and push_addresses(converted) == [OTHER]  # looked at, not asked about, not changed


# ---- CLOSING: what closing the window does (2026-12-11, closing keeps it running) -------------------------------------

def test_closing_shows_keep_running_by_default_and_what_the_file_holds(make):
    screen = make("")
    assert screen.closeChoice.currentText() == "Keep running in the tray"
    assert [b.text() for b in screen.closeChoice.findChildren(QPushButton)] == ["Keep running in the tray", "Quit"]
    assert text_of(screen, "closeNote") == ("Kept running, it still checks your phone inbox and files links. "
                                            "To quit, right-click its icon in the tray and choose Quit.")
    assert make("CLOSE_TO=quit\n").closeChoice.currentText() == "Quit"
    assert make("CLOSE_TO=tray\n").closeChoice.currentText() == "Keep running in the tray"


def test_closing_is_saved_as_close_to_and_counts_as_a_change(make, home):
    screen = make("# mine\n")
    assert screen.has_changes() is False
    screen.closeChoice.setCurrentText("Quit")
    assert screen.has_changes() is True
    screen.saveButton.click()
    assert read_file(home) == "# mine\nCLOSE_TO=quit\n"
    assert load_settings(home, {}).close_to == "quit"
    again = make(None)
    again.closeChoice.setCurrentText("Keep running in the tray")
    assert again.has_changes() is True
    again.saveButton.click()
    assert read_file(home) == "# mine\nCLOSE_TO=tray\n"


def test_an_untouched_closing_choice_is_not_written(make, home):
    screen = make("# mine\n")
    screen.themeChoice.setCurrentText("Light")
    screen.saveButton.click()
    assert read_file(home) == "# mine\nTHEME=Light\n"  # the default stays out of the file
