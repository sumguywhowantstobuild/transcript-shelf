"""The Settings screen: what it shows from the settings file, what Save writes, the laptop key check, the backup test,
the programs found, the theme, the version check, and that it replaces the board inside the window while the line keeps
running. Offscreen Qt. GitHub is always the fake passed in (``tests/fake_github.py``); the Credential Manager is the
real one under the per-test target the autouse fixture swaps in; the background thread is the real one.

The screen is built with its dialogs and its folder picker replaced by recorders, so no box is ever opened."""

import gc
import logging
import threading
import time
import weakref
from datetime import date
from pathlib import Path

import pytest
from fake_github import NOT_FOUND, FakeGitHub, response
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QLineEdit, QListWidget, QPushButton, QScrollArea, QWidget
from test_window import FakeLine

from study_transcriber import _version, credential, net, settings_screen, theme
from study_transcriber.background import Background
from study_transcriber.notices import Notice
from study_transcriber.progress import ProgressBox
from study_transcriber.proc import Result
from study_transcriber.settings import DEFAULT_WORD_LIST, file_stamp, load_settings
from study_transcriber.settings_screen import SettingsScreen, join_words, split_words
from study_transcriber.window import MainWindow

TODAY = date(2026, 11, 20)
INBOX = "someone/inbox"
INBOX_PATH = "/repos/someone/inbox"
ISSUES_PATH = "/repos/someone/inbox/issues?per_page=1"
SECTIONS = ("transcripts", "backup", "phone", "words", "programs", "look", "updates")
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
    assert text_of(screen, "versionLabel") == f"Transcriber {_version.__version__}"


def test_the_defaults_show_when_the_file_is_empty(make, tmp_path):
    screen = make("")
    assert screen.transcriptsEdit.text() == str(tmp_path / "profile" / "projects" / "transcripts")
    assert screen.themeChoice.currentText() == "Dark"
    assert [screen.wordsList.item(i).text() for i in range(screen.wordsList.count())] == split_words(DEFAULT_WORD_LIST)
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

    monkeypatch.setattr("study_transcriber.settings.os.replace", broken)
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
        screen = make("")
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

def test_the_default_word_list_round_trips():
    assert join_words(split_words(DEFAULT_WORD_LIST)) == DEFAULT_WORD_LIST
    assert split_words("Claude, a=b,  n8n ,") == ["Claude", "a=b", "n8n"]
    assert split_words("") == [] and split_words(" , ,") == []
    assert join_words(["a", "b"]) == "a, b."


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


def test_a_list_with_no_words_cannot_be_saved(make, home):
    screen = make("WORD_LIST=Claude.\n")
    screen.wordsList.setCurrentRow(0)
    screen.wordRemove.click()
    screen.saveButton.click()
    assert read_file(home) == "WORD_LIST=Claude.\n" and screen.left == []
    assert "word" in text_of(screen, "statusLine").lower()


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


def test_the_key_status_never_shows_the_key(make, canary):
    screen = make("")
    assert text_of(screen, "keyStatus") == "No laptop key saved yet."
    credential.save(canary)
    screen = make("")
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
    logging.getLogger("study_transcriber.settings_screen").warning("capture check %s", "marker")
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
def test_test_says_whether_the_backup_repository_is_private(make, qtbot, github, answer, ls_remote, words):
    calls = []

    def git_(cmd, **kwargs):
        calls.append(cmd)
        return ls_remote

    github.routes[("GET", BACKUP_PATH)] = answer
    screen = make("", git=git_)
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


def test_changing_the_address_clears_the_old_test_result(make, qtbot, github):
    github.routes[("GET", BACKUP_PATH)] = response(200, {"private": False})
    screen = make("")
    screen.backupEdit.setText(HTTPS)
    screen.backupTest.click()
    settle(qtbot, screen)
    assert "public" in text_of(screen, "backupResult")
    screen.backupEdit.setText(HTTPS + "x")
    assert text_of(screen, "backupResult") == ""


def test_a_test_result_for_an_address_that_was_edited_meanwhile_is_not_shown(make, qtbot, github):
    github.routes[("GET", BACKUP_PATH)] = response(200, {"private": False})
    github.block = threading.Event()
    screen = make("")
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


# ---- what Save tells the running worker ----------------------------------------------------------------------------

def test_save_tells_the_worker_what_it_wrote(make, home):
    told = []
    screen = make("# mine\n", on_saved=told.append)
    screen.backupEdit.setText(HTTPS)
    screen.wordEdit.setText("Obsidian")
    screen.wordAdd.click()
    screen.themeChoice.setCurrentText("Light")
    screen.saveButton.click()
    assert told == [{"TRANSCRIPTS_REMOTE": HTTPS, "WORD_LIST": join_words(split_words(DEFAULT_WORD_LIST) + ["Obsidian"]),
                     "THEME": "Light"}]
    assert "Saved." in screen.left[0] and "next time" not in screen.left[0]  # words and the address apply at once


def test_a_cleared_backup_address_is_told_as_an_empty_address(make):
    told = []
    screen = make(f"TRANSCRIPTS_REMOTE={HTTPS}\n", on_saved=told.append)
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
    monkeypatch.setattr("study_transcriber.settings.os.replace", broken)
    screen.saveButton.click()
    assert told == [] and screen.left == []


def test_only_the_folder_the_inbox_and_the_expiry_wait_for_the_next_start(make):
    screen = make("")
    screen.expiryEdit.setText("2027-01-01")
    screen.saveButton.click()
    assert screen.left[0] == "Saved. The folder, inbox and expiry date are used the next time Transcriber opens."
    screen = make("")
    screen.transcriptsEdit.setText(r"E:\elsewhere")
    screen.saveButton.click()
    assert "next time Transcriber opens" in screen.left[0]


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
    (release("v0.3.0"), "A newer version is out: v0.3.0."),
    (release("v0.2.0"), "You have the newest version."),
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
    window._open_outside = opened.append
    window._notice_action(Notice("ERROR", "check:x", "t"), "open_settings")
    assert opened == [window._home / "settings.env"]
